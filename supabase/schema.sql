-- Riffdesk cloud (V0): profiles, bands, invitations, band playlists, band files.
-- Run once in the Supabase dashboard: SQL Editor > New query > paste this file > Run.
-- Every table has row level security: a user only sees the bands they belong to and what is in them.

-- ------------------------------------------------------------------ profiles
create table if not exists public.profiles (
  id uuid primary key references auth.users on delete cascade,
  display_name text check (char_length(display_name) <= 80),
  created_at timestamptz not null default now()
);

create or replace function public.handle_new_user() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.profiles (id, display_name)
  values (new.id, coalesce(new.raw_user_meta_data ->> 'full_name', split_part(new.email, '@', 1)))
  on conflict (id) do nothing;
  return new;
end $$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created after insert on auth.users
  for each row execute procedure public.handle_new_user();

-- ------------------------------------------------------------------ bands
create table if not exists public.bands (
  id uuid primary key default gen_random_uuid(),
  name text not null check (char_length(name) between 1 and 80),
  created_by uuid not null default auth.uid() references public.profiles on delete cascade,
  created_at timestamptz not null default now()
);

create table if not exists public.band_members (
  band_id uuid not null references public.bands on delete cascade,
  user_id uuid not null references public.profiles on delete cascade,
  role text not null default 'member' check (role in ('owner', 'member')),
  joined_at timestamptz not null default now(),
  primary key (band_id, user_id)
);

create or replace function public.is_member(b uuid) returns boolean
language sql security definer stable set search_path = '' as $$
  select exists (select 1 from public.band_members where band_id = b and user_id = auth.uid())
$$;

create or replace function public.is_owner(b uuid) returns boolean
language sql security definer stable set search_path = '' as $$
  select exists (select 1 from public.band_members where band_id = b and user_id = auth.uid() and role = 'owner')
$$;

-- whoever creates a band owns it
create or replace function public.band_created() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  insert into public.band_members (band_id, user_id, role) values (new.id, new.created_by, 'owner');
  return new;
end $$;

drop trigger if exists on_band_created on public.bands;
create trigger on_band_created after insert on public.bands
  for each row execute procedure public.band_created();

-- the app creates a band through this function: a plain insert ... returning is refused, the creator only
-- becomes a member (trigger above) after the row is checked against the read policy
create or replace function public.create_band(p_name text) returns uuid
language plpgsql security definer set search_path = '' as $$
declare b uuid;
begin
  if auth.uid() is null then
    raise exception 'not signed in';
  end if;
  insert into public.bands (name, created_by) values (trim(p_name), auth.uid()) returning id into b;
  return b;
end $$;

-- ------------------------------------------------------------------ invitations
-- any member can invite an email address; the invitee sees the invitation once logged in with that
-- email and accepts it (accept_invitation). The email itself is sent by the "invite" Edge Function.
create table if not exists public.invitations (
  id uuid primary key default gen_random_uuid(),
  band_id uuid not null references public.bands on delete cascade,
  band_name text,
  email text not null check (email = lower(email) and position('@' in email) > 1),
  invited_by uuid not null default auth.uid() references public.profiles on delete cascade,
  created_at timestamptz not null default now(),
  accepted_at timestamptz,
  unique (band_id, email)
);

create or replace function public.invitation_created() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  new.band_name := (select name from public.bands where id = new.band_id);
  return new;
end $$;

drop trigger if exists on_invitation_created on public.invitations;
create trigger on_invitation_created before insert on public.invitations
  for each row execute procedure public.invitation_created();

create or replace function public.accept_invitation(inv uuid) returns uuid
language plpgsql security definer set search_path = '' as $$
declare b uuid;
begin
  select band_id into b from public.invitations
    where id = inv and email = lower(auth.jwt() ->> 'email') and accepted_at is null;
  if b is null then
    raise exception 'invitation not found';
  end if;
  insert into public.band_members (band_id, user_id) values (b, auth.uid()) on conflict do nothing;
  update public.invitations set accepted_at = now() where id = inv;
  return b;
end $$;

-- ------------------------------------------------------------------ band playlists
create table if not exists public.cloud_playlists (
  id uuid primary key default gen_random_uuid(),
  band_id uuid not null references public.bands on delete cascade,
  name text not null check (char_length(name) between 1 and 120),
  rev bigint not null default 1,
  updated_at timestamptz not null default now(),
  updated_by uuid default auth.uid() references public.profiles on delete set null
);

-- files are in the storage bucket "band-files" at <band id>/<sha256>.<ext> (content addressed)
create table if not exists public.cloud_songs (
  id uuid primary key default gen_random_uuid(),
  playlist_id uuid not null references public.cloud_playlists on delete cascade,
  position int not null,
  song_key text not null,            -- stable id of the song across saves and machines
  title text,
  artist text,
  made_from text,
  score_file text,                   -- storage path of the score
  score_ext text,
  audio_file text,                   -- storage path of the MP3
  audio_src_sha text,                -- sha256 of the uploader's original audio (recognises it)
  sync jsonb,                        -- [[played bar index, audio seconds], ...]
  lyrics text,                       -- for the song sheet ("[Section]" lines place each part)
  lyrics_lines jsonb,                -- lyrics placed on the score: [[tick, line], ...]
  loops jsonb                        -- saved practice loops: [{name, a, b (played bars), speed}]
);
alter table public.cloud_songs add column if not exists lyrics text;
alter table public.cloud_songs add column if not exists lyrics_lines jsonb;
alter table public.cloud_songs add column if not exists loops jsonb;
create index if not exists cloud_songs_playlist on public.cloud_songs (playlist_id, position);

-- the whole playlist in one transaction, with optimistic locking: base_rev must be the revision the
-- client last saw (null for a new playlist), else 'conflict'
-- the oldest app version allowed to write band playlists (raise it when a release changes what a playlist
-- holds: older apps would drop the new fields for everyone); read by the app before syncing
create table if not exists public.app_config (
  key text primary key,
  value text not null
);
insert into public.app_config (key, value) values ('min_version', '0.0.0') on conflict (key) do nothing;

create or replace function public.version_num(v text) returns int[]
language sql immutable set search_path = '' as $$
  select coalesce(array_agg(coalesce(nullif(regexp_replace(x, '[^0-9]', '', 'g'), ''), '0')::int order by n), '{}')
         || array[0, 0, 0]
  from unnest(string_to_array(split_part(ltrim(coalesce(v, '0'), 'vV'), '-', 1), '.')) with ordinality as t(x, n)
$$;

drop function if exists public.save_playlist(uuid, uuid, text, jsonb, bigint);
create or replace function public.save_playlist(p_band uuid, p_id uuid, p_name text, p_songs jsonb,
                                                p_base_rev bigint, p_app_version text default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare pid uuid; r bigint; mv text;
begin
  select value into mv from public.app_config where key = 'min_version';
  if mv is not null and (public.version_num(p_app_version))[1:3] < (public.version_num(mv))[1:3] then
    raise exception 'update_required: the band needs Riffdesk % or newer', mv;
  end if;
  if not public.is_member(p_band) then
    raise exception 'not a member of this band';
  end if;
  if p_id is null then
    insert into public.cloud_playlists (band_id, name) values (p_band, p_name) returning id, rev into pid, r;
  else
    update public.cloud_playlists set name = p_name, rev = rev + 1, updated_at = now(), updated_by = auth.uid()
      where id = p_id and band_id = p_band and rev = p_base_rev returning id, rev into pid, r;
    if pid is null then
      if exists (select 1 from public.cloud_playlists where id = p_id) then
        raise exception 'conflict';
      end if;
      raise exception 'playlist not found';
    end if;
    delete from public.cloud_songs where playlist_id = pid;
  end if;
  insert into public.cloud_songs (playlist_id, position, song_key, title, artist, made_from, score_file, score_ext,
                                  audio_file, audio_src_sha, sync, lyrics, lyrics_lines, loops)
  select pid, (s ->> 'position')::int, s ->> 'song_key', s ->> 'title', s ->> 'artist', s ->> 'made_from',
         s ->> 'score_file', s ->> 'score_ext', s ->> 'audio_file', s ->> 'audio_src_sha', s -> 'sync', s ->> 'lyrics',
         s -> 'lyrics_lines', s -> 'loops'
  from jsonb_array_elements(p_songs) as s;
  return jsonb_build_object('id', pid, 'rev', r);
end $$;

-- ------------------------------------------------------------------ row level security
alter table public.profiles enable row level security;
alter table public.bands enable row level security;
alter table public.band_members enable row level security;
alter table public.invitations enable row level security;
alter table public.cloud_playlists enable row level security;
alter table public.cloud_songs enable row level security;
alter table public.app_config enable row level security;
drop policy if exists "everyone reads" on public.app_config;
create policy "everyone reads" on public.app_config for select to authenticated using (true);

drop policy if exists "own or band mates" on public.profiles;
create policy "own or band mates" on public.profiles for select to authenticated using (
  id = auth.uid() or exists (
    select 1 from public.band_members a join public.band_members b on a.band_id = b.band_id
    where a.user_id = auth.uid() and b.user_id = profiles.id));
drop policy if exists "edit own" on public.profiles;
create policy "edit own" on public.profiles for update to authenticated using (id = auth.uid())
  with check (id = auth.uid());

drop policy if exists "members see" on public.bands;
create policy "members see" on public.bands for select to authenticated using (public.is_member(id));
drop policy if exists "anyone creates" on public.bands;
create policy "anyone creates" on public.bands for insert to authenticated with check (created_by = auth.uid());
drop policy if exists "owner edits" on public.bands;
create policy "owner edits" on public.bands for update to authenticated using (public.is_owner(id));
drop policy if exists "owner deletes" on public.bands;
create policy "owner deletes" on public.bands for delete to authenticated using (public.is_owner(id));

drop policy if exists "members see" on public.band_members;
create policy "members see" on public.band_members for select to authenticated using (public.is_member(band_id));
drop policy if exists "leave or owner removes" on public.band_members;
create policy "leave or owner removes" on public.band_members for delete to authenticated
  using (user_id = auth.uid() or public.is_owner(band_id));

drop policy if exists "members and invitee see" on public.invitations;
create policy "members and invitee see" on public.invitations for select to authenticated
  using (public.is_member(band_id) or email = lower(auth.jwt() ->> 'email'));
drop policy if exists "members invite" on public.invitations;
create policy "members invite" on public.invitations for insert to authenticated
  with check (public.is_member(band_id) and invited_by = auth.uid());
drop policy if exists "members or invitee delete" on public.invitations;
create policy "members or invitee delete" on public.invitations for delete to authenticated
  using (public.is_member(band_id) or email = lower(auth.jwt() ->> 'email'));

drop policy if exists "members see" on public.cloud_playlists;
create policy "members see" on public.cloud_playlists for select to authenticated using (public.is_member(band_id));
drop policy if exists "members delete" on public.cloud_playlists;
create policy "members delete" on public.cloud_playlists for delete to authenticated using (public.is_member(band_id));

drop policy if exists "members see" on public.cloud_songs;
create policy "members see" on public.cloud_songs for select to authenticated using (exists (
  select 1 from public.cloud_playlists p where p.id = playlist_id and public.is_member(p.band_id)));

-- ------------------------------------------------------------------ privileges
-- recent projects no longer grant the API roles access to new tables: grant signed-in users what the
-- policies above then filter; anonymous visitors get nothing
grant usage on schema public to authenticated;
grant select, update on public.profiles to authenticated;
grant select, insert, update, delete on public.bands to authenticated;
grant select, delete on public.band_members to authenticated;
grant select, insert, delete on public.invitations to authenticated;
grant select, delete on public.cloud_playlists to authenticated;
grant select on public.cloud_songs to authenticated;
grant select on public.app_config to authenticated;
revoke all on public.profiles, public.bands, public.band_members, public.invitations, public.cloud_playlists,
  public.cloud_songs from anon;
revoke execute on function public.accept_invitation(uuid), public.save_playlist(uuid, uuid, text, jsonb, bigint, text),
  public.is_member(uuid), public.is_owner(uuid), public.create_band(text) from public, anon;
grant execute on function public.accept_invitation(uuid), public.save_playlist(uuid, uuid, text, jsonb, bigint, text),
  public.is_member(uuid), public.is_owner(uuid), public.create_band(text) to authenticated;

-- ------------------------------------------------------------------ storage
insert into storage.buckets (id, name, public) values ('band-files', 'band-files', false)
  on conflict (id) do nothing;

drop policy if exists "band members read" on storage.objects;
create policy "band members read" on storage.objects for select to authenticated using (
  bucket_id = 'band-files' and public.is_member(((storage.foldername(name))[1])::uuid));
drop policy if exists "band members upload" on storage.objects;
create policy "band members upload" on storage.objects for insert to authenticated with check (
  bucket_id = 'band-files' and public.is_member(((storage.foldername(name))[1])::uuid));

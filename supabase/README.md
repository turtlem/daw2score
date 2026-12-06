# Riffdesk band server (Supabase)

Riffdesk lets band members share playlists: each member signs in, joins the band by email invitation, and
*Sync* in the Playlists window brings every band playlist with its scores, the MP3 of each song and the
score/audio sync. Each member separates the instruments on their own computer. The server is a Supabase
project (Postgres + auth + file storage) that you own. The app only talks to it when someone signs in, shares
or syncs.

Setup is done once, by whoever builds or distributes the app.

## 1. Project

1. Create a project on <https://supabase.com> (the free plan is enough to start).
2. **SQL Editor** › *New query*: paste [`schema.sql`](schema.sql) and click *Run*. It creates the tables,
   the access rules (a member only sees their bands' data) and the private `band-files` storage bucket. You
   can run it again after an update.

## 2. Sign-in

**Authentication › Sign In / Providers**

- **Email**: on by default. Keep *Confirm email* on.
- **Google**:
  1. In the Google Cloud console, go to *APIs & Services › Credentials › Create credentials › OAuth client ID*,
     type *Web application*.
  2. Add the authorized redirect URI `https://<project>.supabase.co/auth/v1/callback`. The *OAuth consent
     screen* must exist; *External* is fine.
  3. Paste the client ID and secret into the Google provider in Supabase.
- Facebook and Apple can be turned on the same way later. The app's browser sign-in takes the provider name
  (`cloud.Client.sign_in_browser("facebook")`), so only a button needs to be added.

**Authentication › URL Configuration** › *Redirect URLs*: add `http://localhost:53682/callback`. This is where
the browser hands the Google sign-in back to the app.

**Authentication › Emails** (templates). The app signs in with a 6-digit code typed into the window, so the
code must appear in the emails:

- **Magic Link** and **Confirm signup**: add `Your Riffdesk code: <b>{{ .Token }}</b>` to the body.
- **Invite user**: sent to a new address that a member invited. For example:
  `You are invited to join {{ .Data.riffdesk_band }} on Riffdesk. Install Riffdesk, click "Sign in" and enter this email address: the invitation will be waiting.`

**Custom SMTP** (*Authentication › Emails › SMTP Settings*). Supabase's built-in mailer sends only a few emails
per hour and is meant for testing. For a real band, set up an SMTP provider. Brevo, Resend and Mailjet all have
free tiers.

## 3. Invitation emails (Edge Function)

Inviting works without the function: the invitation is recorded and the invitee sees it when they sign in with
that address. The function also sends the email.

- **Dashboard**: open *Edge Functions › Deploy a new function › Via Editor*, name it `invite`, paste
  [`functions/invite/index.ts`](functions/invite/index.ts) and deploy. Keep *Verify JWT* on.
- **Command line**:

  ```
  npx supabase login
  npx supabase functions deploy invite --project-ref <project ref>
  ```

## 4. Connect the app

Copy the project URL and the public key from *Project Settings › API*: either the `anon` key or the
`publishable` key. This key is meant to be shipped in clients; the access rules protect the data. **Never use the
`service_role` / secret key.** Then do one of the following:

- **For an installer**: write `gp_export/cloud_config.json` before `packaging/build.py`. The file is git-ignored
  and bundled when present.

  ```json
  {"url": "https://<project>.supabase.co", "anon_key": "<public key>"}
  ```

- **On one computer**: put the same file at `%LOCALAPPDATA%\Riffdesk\cloud.json`, or at
  `~/Library/Application Support/Riffdesk/cloud.json` on macOS.
- **For development**: set the environment variables `RIFFDESK_SUPABASE_URL` and `RIFFDESK_SUPABASE_KEY`.

## Requiring a newer app version (band sync)

The table `app_config` holds `min_version` (`0.0.0` = any version). When a Riffdesk release changes what a
band playlist holds (as lyrics did), set it to that release in *Table Editor → app_config* after publishing it:
older apps can still be used, but *Share with the band* and *Sync* ask to update first (and the server
refuses their writes), so an old app never drops the new fields for everyone.

## Limits of the free plan

| Limit | Value |
|---|---|
| File storage | 1 GB (about 5–10 MB per song as MP3) |
| Largest file | 50 MB (the app re-encodes audio over 40 MB) |
| Paused project | After a week without any request; it restarts from the dashboard |

## How sync works (V0)

- **Upload**: *Share with the band…* uploads a playlist. Scores and MP3s are stored once under
  `<band id>/<sha256>.<ext>`, so re-sharing an unchanged song sends nothing.
- **Sync** runs when the Playlists window opens and with the *Sync* button:
  - a playlist changed only on one side is copied to the other;
  - a playlist changed on both sides gets the band's version, and yours is kept as `<name> (mine)`;
  - received files go to `Documents/Riffdesk/<band>/<playlist>/`;
  - the instruments of new songs are separated in the background.
- **Delete**: deleting a shared playlist deletes it for the whole band; everyone keeps their local files.

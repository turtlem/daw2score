// Riffdesk: invite an email address to a band and email them.
// Deploy: supabase functions deploy invite   (see supabase/README.md)
// POST {band_id, email} with the caller's access token. The invitation row is inserted as the caller
// (row level security checks they are a member of the band); then the invitee gets an email: the
// "Invite user" template for a new address, the "Magic Link" template for an existing account.
import { createClient } from "npm:@supabase/supabase-js@2.49.4";

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
};

function reply(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { ...cors, "Content-Type": "application/json" } });
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  const url = Deno.env.get("SUPABASE_URL")!;
  const anon = Deno.env.get("SUPABASE_ANON_KEY")!;
  const service = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
  let body: { band_id?: string; email?: string };
  try {
    body = await req.json();
  } catch {
    return reply({ error: "bad request" }, 400);
  }
  const email = (body.email ?? "").trim().toLowerCase();
  if (!body.band_id || !email.includes("@")) return reply({ error: "band_id and email are required" }, 400);

  // as the caller: the policies decide whether they may invite to this band
  const asCaller = createClient(url, anon, { global: { headers: { Authorization: req.headers.get("Authorization") ?? "" } } });
  let { data: inv, error } = await asCaller.from("invitations")
    .insert({ band_id: body.band_id, email }).select("id, band_name").single();
  if (error?.code === "23505") {  // already invited: send the email again
    ({ data: inv, error } = await asCaller.from("invitations").select("id, band_name")
      .eq("band_id", body.band_id).eq("email", email).single());
  }
  if (error || !inv) return reply({ error: error?.message ?? "not allowed" }, 403);

  const admin = createClient(url, service);
  const data = { riffdesk_band: inv.band_name ?? "" };
  const invited = await admin.auth.admin.inviteUserByEmail(email, { data });
  if (!invited.error) return reply({ id: inv.id, emailed: "invite" });
  // already has an account: a sign-in link reminds them (the invitation waits in the app)
  const otp = await createClient(url, anon).auth.signInWithOtp({ email, options: { shouldCreateUser: false } });
  if (!otp.error) return reply({ id: inv.id, emailed: "magiclink" });
  return reply({ id: inv.id, emailed: null, warning: otp.error.message });
});

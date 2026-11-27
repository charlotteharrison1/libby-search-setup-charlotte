// Password gate for every page and data file (HTTP Basic auth; any username).
// The password is the PASSWORD secret on the Pages project:
//   npx wrangler pages secret put PASSWORD --project-name one-off-scrape
// No secret set = nobody gets in (fails closed).
export async function onRequest({ request, env, next }) {
  const [scheme, encoded] = (request.headers.get("Authorization") || "").split(" ");
  if (env.PASSWORD && scheme === "Basic" && encoded) {
    const password = atob(encoded).split(":").slice(1).join(":");
    if (password === env.PASSWORD) return next();
  }
  return new Response("Password required", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="One-off scrape", charset="UTF-8"' },
  });
}

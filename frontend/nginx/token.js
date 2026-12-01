// The Google identity token that nginx sends to `app` (njs, nginx's JavaScript module).
//
// On Cloud Run, `app` accepts only callers with the invoker role, so each forwarded call carries
// `Authorization: Bearer <identity token>` of this service's account (map-frontend). The token
// comes from the metadata server and lasts an hour; the shared dict `tokens` keeps it for 50
// minutes (default.conf.template), so most requests reuse it.
//
// ID_TOKEN_AUDIENCE is app's URL. Unset (Compose), no token is sent: the local app needs none.
// GCE_METADATA_HOST overrides the metadata server's address, as in Google's client libraries.

const AUDIENCE = process.env.ID_TOKEN_AUDIENCE || '';
const METADATA_HOST = process.env.GCE_METADATA_HOST || '169.254.169.254';

// js_content of the internal location /_id_token, which auth_request calls before each forward.
// It answers 204 with the token in X-Id-Token (empty without an audience), or 500.
async function idToken(r) {
    if (!AUDIENCE) {
        r.return(204);
        return;
    }
    let token = ngx.shared.tokens.get(AUDIENCE);
    if (!token) {
        const url = `http://${METADATA_HOST}/computeMetadata/v1/instance/service-accounts/default/identity`
            + `?audience=${encodeURIComponent(AUDIENCE)}`;
        try {
            const reply = await ngx.fetch(url, {headers: {'Metadata-Flavor': 'Google'}});
            if (!reply.ok) {
                throw new Error(`the metadata server answered ${reply.status}`);
            }
            token = (await reply.text()).trim();
        } catch (e) {
            r.error(`no identity token for app: ${e.message}`);
            r.return(500);
            return;
        }
        ngx.shared.tokens.set(AUDIENCE, token);
    }
    r.headersOut['X-Id-Token'] = token;
    r.return(204);
}

export default {idToken};

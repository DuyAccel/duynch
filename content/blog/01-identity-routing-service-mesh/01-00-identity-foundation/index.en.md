---
title: "Part 1: Keycloak and OAuth2-Proxy integration"
date: 2024-09-02T10:00:00Z
draft: false
author: Nguyễn Châu Hiếu Duy
tags: ['Security', 'ServiceMesh', 'Keycloak']
series: ["Zero Trust in Practice"]
weight: 1
summary: "Configure Keycloak and OAuth2-Proxy and register them with Istio, so any web app gets login without a single line of code."
image: "cover.light.svg"
---
This part configures Keycloak and OAuth2-Proxy so that any web app gets authentication without writing a single line of code. Everything the rest of the series builds - centralized authorization (Part 2) and identity-based routing (Part 3) - stands on this foundation.

## Requirements

- A Kubernetes cluster with the Gateway API CRDs and Istio in **ambient mode** (istiod, istio-cni, ztunnel).
- A Keycloak reachable over HTTPS, `https://iam.duynch.lab` in this post.
- DNS pointing `*.duynch.lab` at the gateway IP, and a TLS Secret `duynch-lab-tls` for that domain in namespace `ingress-internal`.

The domain `duynch.lab`, the IP `192.168.10.241` and the internal CA `DuyHomelab Root CA` belong to the example environment; replace them with your own. Secrets are replaced with placeholders such as `<KEYCLOAK-CLIENT-SECRET>`.

## Architecture overview

The diagram below is the whole lab this series builds. Part 1 takes care of the purple pieces: Keycloak issues identities and OAuth2-Proxy holds the login session. The next two parts switch on the orange and blue pieces.

{{< d2 src="architecture" alt="Lab architecture: the browser goes through iam-gateway, which asks oauth2-proxy (backed by Keycloak) and then tunnels the request over HBONE to the demo-app waypoint, which routes to stable or canary" caption="The architecture of the whole series. Purple: identity (Part 1) · Orange: edge access control (Part 2) · Blue: in-mesh routing (Part 3)." >}}

The core idea is that OAuth2-Proxy runs in *middleware* (auth check) mode: the edge proxy (the Envoy behind the Istio Gateway) sends a "check" request to OAuth2-Proxy for every user request, and when the user is not logged in, OAuth2-Proxy redirects them to **Keycloak**. When the session is valid, OAuth2-Proxy answers `200` and the edge proxy forwards the traffic to the actual application.

Why `middleware` mode rather than `reverse-proxy` mode (standing in front of the app and proxying all of its traffic)?

- OAuth2-Proxy **does not handle all the traffic** to the app - it only receives the check requests → far less resource usage, and it never becomes a bottleneck for every byte.
- **Configuration is centralized**: putting another application behind the login takes one route and one rule, not another OAuth2-Proxy instance.

`reverse-proxy` mode is far easier to set up, but it only makes sense when two or three applications need protecting.

The components of the lab:

| Component | Namespace / Domain | Role |
|---|---|---|
| Keycloak | `iam.duynch.lab` (realm `demo-app`) | Identity Provider, issues JWTs |
| OAuth2-Proxy v7.6.0 | namespace `iam-staging` | Auth checkpoint (OIDC client) |
| Istio Gateway | `iam-gateway` in namespace `ingress-internal` | Cluster entrypoint (edge) |
| Waypoint | `waypoint` in namespace `demo-app` | Ambient mesh L7 proxy (used in Part 3) |
| Demo App | namespace `demo-app` | Demo web app (nginx) for the SSO flow |

## Preparing the infrastructure: Gateway API, namespace and waypoint

The cluster entrypoint is defined with the **Gateway API** (instead of Istio's older `Gateway`/`VirtualService` CRDs). The gateway gets a fixed IP from Cilium LB IPAM through an annotation, terminates TLS at the edge, and only accepts routes from namespaces labeled `networking-zone: internal`:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata:
  name: iam-gateway
  namespace: ingress-internal
  annotations:
    io.cilium/lb-ipam-ips: 192.168.10.241   # LoadBalancer IP assigned by Cilium
spec:
  gatewayClassName: istio
  listeners:
    # HTTP listener: only redirects everything to HTTPS
    - allowedRoutes:
        namespaces:
          from: Selector
          selector:
            matchLabels:
              networking-zone: internal
      name: http2
      port: 80
      protocol: HTTP
    # HTTPS listener: terminates TLS with the internal certificate
    - allowedRoutes:
        namespaces:
          from: Selector
          selector:
            matchLabels:
              networking-zone: internal
      name: https
      port: 443
      protocol: HTTPS
      tls:
        certificateRefs:
          - group: ""
            kind: Secret
            name: duynch-lab-tls
        mode: Terminate
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: iam-http2https
  namespace: ingress-internal
spec:
  parentRefs:
    - group: gateway.networking.k8s.io
      kind: Gateway
      name: iam-gateway
      sectionName: http2
  rules:
    - filters:
        - requestRedirect:
            scheme: https
            statusCode: 301
          type: RequestRedirect
      matches:
        - path:
            type: PathPrefix
            value: /
```

With `gatewayClassName: istio`, Istio creates the gateway's Deployment and Service for you, named `<gateway-name>-istio` - here `iam-gateway-istio` in namespace `ingress-internal`. That name shows up again when debugging in Part 2 and in a SPIFFE identity in Part 3.

Next is the namespace of the demo app. All three labels matter for the ambient mesh:

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: demo-app
  labels:
    istio.io/dataplane-mode: ambient   # workloads use ztunnel, no sidecar
    istio.io/use-waypoint: waypoint    # L7 traffic must pass the "waypoint"
    networking-zone: internal          # allows attaching HTTPRoutes to iam-gateway
```

- `istio.io/dataplane-mode: ambient`: pods in this namespace use the ambient dataplane - the ztunnel on every node encrypts their traffic with mTLS, no sidecar needed.
- `istio.io/use-waypoint: waypoint`: declares the waypoint named `waypoint` as the L7 processor for the namespace's services.
- `networking-zone: internal`: the label `iam-gateway`'s `allowedRoutes` uses to accept HTTPRoutes from this namespace.

Since the namespace already points at a waypoint called `waypoint`, create it right here. It carries no L7 policy yet, so traffic passing through it is unchanged; its real job is explained in Part 3. Creating it early keeps the lab consistent if you follow the parts in order:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata:
  name: waypoint
  namespace: demo-app
spec:
  gatewayClassName: istio-waypoint
  listeners:
    - name: mesh
      port: 15008
      protocol: HBONE
```

## Keycloak configuration

To use Keycloak, we need to register a client for OAuth2-Proxy. If you are not familiar with Keycloak/IdP/OIDC, just think of this `client` as a `user`, but for an ***application***. Through this client, the application exchanges an authorization code for tokens and learns whether the user logged in successfully.

In the Keycloak Admin Console (`https://iam.duynch.lab`), follow these steps:

1. **Create the Realm** `demo-app` - isolated from the other realms on the same Keycloak.
2. **Create the Client** `istio-oauth2-proxy`:
   - `Client authentication: On` (confidential client - has a client secret).
   - `Standard flow: On` (Authorization Code Flow).
   - `Valid redirect URIs`: `https://demo-app.duynch.lab/oauth2/callback` - exactly the path OAuth2-Proxy listens on.
   - `Web origins`: `https://demo-app.duynch.lab`.
   - `PKCE Method: S256` - Keycloak rejects any authorization request without a `code_challenge`, matching OAuth2-Proxy's `code_challenge_method` below.
   - `Direct access grants: Off` - this client only needs the Authorization Code Flow; Part 3 turns the grant on briefly for a test and off again.

   {{< screenshot src="screenshots/keycloak-client-settings.webp" alt="Settings tab of the istio-oauth2-proxy client: Valid redirect URIs https://demo-app.duynch.lab/oauth2/callback, Web origins https://demo-app.duynch.lab, Client authentication on, only Standard flow selected, PKCE Method S256" caption="The `istio-oauth2-proxy` client (Keycloak 26.5): Access settings and Capability config." >}}

3. **Declare the `early_access` attribute in the User Profile** (Realm settings → User profile → Create attribute). Since Keycloak 24 the User Profile is always on and *unmanaged attributes* are disabled by default: an attribute that is not declared cannot be set on users, and the mapper in the next step has nothing to read. Two settings are required:
   - **Who can edit: Admin only.** This attribute decides who gets the canary. If User is ticked as well, Alice or Bob can change it themselves in the Account Console and put themselves on the canary - and everything Part 3 does to stop clients from setting the header becomes pointless.
   - **An `options` validator** with the two values `true`/`false`, so an admin cannot type `yes` or `1` by mistake: a boolean mapper reads those values as `false`.

   {{< screenshot src="screenshots/keycloak-user-profile-early-access.webp" alt="Edit attribute page for early_access: display name Early access, not multivalued, Who can edit and Who can view only have Admin ticked, an options validator with the values true and false" caption="The `early_access` attribute in the User Profile: only admins can view and edit it, and the value is limited to `true`/`false`." >}}

4. **Create a protocol mapper** for the `early_access` claim: Clients → `istio-oauth2-proxy` → Client scopes → `istio-oauth2-proxy-dedicated` → Add mapper → By configuration → **User Attribute**:
   - User Attribute: `early_access`, Token Claim Name: `early_access`, Claim JSON Type: `boolean`.
   - **Add to ID token: On** - mandatory, because what OAuth2-Proxy hands downstream is the *ID token* (explained in the OAuth2-Proxy section).

   {{< screenshot src="screenshots/keycloak-mapper-early-access.webp" alt="Mapper details of the User Attribute mapper early_access: User Attribute early_access, Token Claim Name early_access, Claim JSON Type boolean, Add to ID token and Add to access token on" caption="The `early_access` mapper in the client's dedicated scope." >}}

   The claim is not used in Part 1 yet, but it is the raw material for the claims-based routing in Part 3, so create the mapper right after the client.
5. **Create test users**: `alice` with the attribute `early_access=true`, `bob` without it, and set passwords for both (Credentials tab, `Temporary` off). Fill in email, first name and last name and turn on **Email verified** as well: the default User Profile requires those three fields, and without them Keycloak stops the first login with an "Update profile" form; OAuth2-Proxy, by default, rejects an ID token with `email_verified: false`.

   {{< screenshot src="screenshots/keycloak-user-alice.webp" alt="Details tab of user alice: email alice@duynch.lab, first name Alice, last name Tester, and an Early access field set to true" caption="Because the attribute is declared, `Early access` shows up as its own field in the user form." >}}

Before leaving Keycloak, check the result without logging in: Clients → `istio-oauth2-proxy` → Client scopes → **Evaluate**, pick user `alice`, add the `profile` scope (OAuth2-Proxy asks for `openid email profile` by default), then open **Generated ID token**. The claim `"early_access": true` must be there, as a boolean rather than the string `"true"`. Pick `bob` and the claim is absent.

{{< screenshot src="screenshots/keycloak-evaluate-id-token.webp" alt="Evaluate tab of the istio-oauth2-proxy client with scopes openid and profile and user alice: the generated ID token has aud istio-oauth2-proxy, typ ID and early_access true" caption="A sample ID token for Alice generated by Keycloak: `aud` is the client ID, `typ` is `ID`, and `early_access: true` is present." >}}

If Keycloak uses a certificate issued by an internal CA (`DuyHomelab Root CA` in the example), OAuth2-Proxy **fails** the TLS handshake with the issuer URL until that CA is available inside its container. The OAuth2-Proxy deployment below takes care of it.

## OAuth2-Proxy configuration

OAuth2-Proxy runs in namespace `iam-staging`. First create a Secret holding the client secret (the **Credentials** tab of the `istio-oauth2-proxy` client) and a cookie secret:

```bash
$ kubectl -n iam-staging create secret generic oauth2-proxy-secrets \
    --from-literal=OAUTH2_PROXY_CLIENT_SECRET='<KEYCLOAK-CLIENT-SECRET>' \
    --from-literal=OAUTH2_PROXY_COOKIE_SECRET="$(openssl rand -base64 32 | tr -- '+/' '-_')"
```

OAuth2-Proxy reads every option from environment variables prefixed with `OAUTH2_PROXY_`, so neither value has to appear in the config file or in Git. The cookie secret must be 16, 24 or 32 bytes; the `openssl` command above is how the OAuth2-Proxy documentation recommends generating it. In a real environment, manage this Secret with External Secrets or Vault instead of creating it by hand.

The rest of the configuration lives in a ConfigMap:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: oauth2-proxy-config
  namespace: iam-staging
data:
  oauth2-proxy.cfg: |
    provider = "oidc"
    provider_ca_files = "/etc/pki/tls/cacert.pem"     # internal CA of Keycloak
    skip_provider_button = "true"
    client_id = "istio-oauth2-proxy"
    code_challenge_method = "S256"                    # PKCE
    oidc_issuer_url = "https://iam.duynch.lab/realms/demo-app"
    http_address = "0.0.0.0:4180"
    reverse_proxy = "true"
    upstreams = [ "static://200" ]
    email_domains = [ "*" ]
    cookie_secure = "false"                           # lab - use true in production
    cookie_refresh = "4m"
    cookie_domains = [ ".duynch.lab" ]
    whitelist_domains = [ ".duynch.lab" ]
    set_authorization_header = "true"
  error.html: |
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="utf-8">
        <title>Redirecting...</title>
        <script>
            window.location.replace("/");
        </script>
    </head>
    <body>
    </body>
    </html>
  cacert.pem: |
    # ... the DuyHomelab Root CA certificate goes here ...
```

Some notable lines:

- `reverse_proxy = "true"` + `upstreams = [ "static://200" ]`: this pair defines the whole operating mode. OAuth2-Proxy **does not proxy to any backend** - every request carrying a valid session gets an instant `200 OK`. That turns it into a pure "auth service", and Envoy (the gateway) uses this response to decide pass or block. `reverse_proxy` also makes OAuth2-Proxy trust the `X-Forwarded-*` headers sent by the gateway, which it needs to build correct redirect URLs.
- `oidc_issuer_url`: OAuth2-Proxy auto-discovers the OIDC metadata (`.well-known/openid-configuration`) from the issuer - authorization endpoint, token endpoint and JWKS.
- `code_challenge_method = "S256"`: enables PKCE for the Authorization Code Flow, so a stolen authorization code cannot be replayed.
- `provider_ca_files` + the `cacert.pem` file: the fix for the internal-CA problem above. The Root CA certificate is mounted into the container at `/etc/pki/tls/cacert.pem` so the TLS handshake with Keycloak succeeds.
- `cookie_domains = [ ".duynch.lab" ]`: the `_oauth2_proxy` cookie is set on the parent domain, so **all subdomains** share one login session - the core of the SSO experience across internal tools. `whitelist_domains` allows redirecting back to any of those subdomains after login.
- `cookie_refresh = "4m"`: whenever the session is older than 4 minutes, OAuth2-Proxy uses the refresh token to get fresh tokens from Keycloak. Keycloak tokens live 5 minutes by default, so 4 minutes keeps the token OAuth2-Proxy hands out always valid.
- `set_authorization_header = "true"`: when the session is valid, OAuth2-Proxy puts **`Authorization: Bearer <ID token>`** on the *response* of the check request. Note: this is the **ID token**, not the access token. Being a response header, it goes nowhere by itself - in the ExtensionProvider step below we tell Envoy to copy it into the request sent to the application. This detail looks useless here but it is the key to Part 3: Istio will read this very JWT to route by claims.
- `error.html`: a custom template. When oauth2-proxy hits an error (for example the user clicks "Sign in" while already logged in), instead of a blank error page, this template sends them back to the homepage with a tiny JS redirect.

The Deployment and Service:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: oauth2-proxy
  namespace: iam-staging
  labels:
    app: oauth2-proxy
spec:
  replicas: 1
  selector:
    matchLabels:
      app: oauth2-proxy
  template:
    metadata:
      labels:
        app: oauth2-proxy
    spec:
      containers:
        - name: oauth2-proxy
          image: quay.io/oauth2-proxy/oauth2-proxy:v7.6.0
          args:
            - --config=/etc/oauth2_proxy/oauth2-proxy.cfg
            - --reverse-proxy=true
            - --custom-templates-dir=/etc/oauth2_proxy/templates
          envFrom:
            - secretRef:
                name: oauth2-proxy-secrets   # OAUTH2_PROXY_CLIENT_SECRET, OAUTH2_PROXY_COOKIE_SECRET
          ports:
            - containerPort: 4180
              name: http
          volumeMounts:
            - name: config
              mountPath: /etc/oauth2_proxy/oauth2-proxy.cfg
              subPath: oauth2-proxy.cfg
            - name: config
              mountPath: /etc/pki/tls/cacert.pem
              subPath: cacert.pem
            - name: config
              mountPath: /etc/oauth2_proxy/templates/error.html
              subPath: error.html
              readOnly: true
      volumes:
        - name: config
          configMap:
            name: oauth2-proxy-config
---
apiVersion: v1
kind: Service
metadata:
  name: oauth2-proxy
  namespace: iam-staging
spec:
  selector:
    app: oauth2-proxy
  ports:
    - name: http-oauth2
      port: 4180
      targetPort: 4180
```

## Routing: the /oauth2 path and the demo app

Before enabling anything at the mesh layer, two routes are needed: one for the OAuth2 flow (login/callback/logout) to reach OAuth2-Proxy, and one for the main traffic to reach the demo app:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: auth-route
  namespace: iam-staging
spec:
  parentRefs:
    - name: iam-gateway
      namespace: ingress-internal
  hostnames:
    - "demo-app.duynch.lab"
  rules:
    - matches:
        - path:
            type: PathPrefix
            value: /oauth2
      backendRefs:
        - name: oauth2-proxy
          port: 4180
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: demo-app-route
  namespace: demo-app
spec:
  parentRefs:
    - name: iam-gateway
      namespace: ingress-internal
  hostnames:
    - "demo-app.duynch.lab"
  rules:
    - backendRefs:
        - name: demo-app-stable
          port: 80
```

> `auth-route` lives in namespace `iam-staging`, so that namespace also needs the `networking-zone: internal` label to be allowed onto `iam-gateway`.

Meanwhile, the demo app is just nginx serving a static page loaded from a ConfigMap:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: app-content
  namespace: demo-app
data:
  stable.html: "<h1>Welcome to Demo App - STABLE</h1>"
  canary.html: "<h1>Welcome to Demo App - CANARY</h1>"  # for Part 3
---
apiVersion: v1
kind: Service
metadata:
  name: demo-app-stable
  namespace: demo-app
  labels:
    # Forces ingress-gateway traffic through the waypoint (explained in Part 3)
    istio.io/ingress-use-waypoint: "true"
spec:
  selector:
    app: demo-app-stable
  ports:
    - port: 80
      targetPort: 80
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: demo-app-stable
  namespace: demo-app
spec:
  replicas: 1
  selector:
    matchLabels:
      app: demo-app-stable
  template:
    metadata:
      labels:
        app: demo-app-stable
    spec:
      containers:
        - name: nginx
          image: nginx:alpine
          ports:
            - containerPort: 80
          volumeMounts:
            - name: html
              mountPath: /usr/share/nginx/html/index.html
              subPath: stable.html
      volumes:
        - name: html
          configMap:
            name: app-content
```

## Registering OAuth2-Proxy into the Istio Mesh: ExtensionProvider

The last step connects OAuth2-Proxy to Istio: register OAuth2-Proxy as an **extension provider** in the mesh config. At this point Istio only *knows about* an external authorization service; *forcing* traffic through it is the topic of Part 2:

```yaml
apiVersion: install.istio.io/v1alpha1
kind: IstioOperator
spec:
  meshConfig:
    extensionProviders:
      - name: oauth2-proxy
        envoyExtAuthzHttp:
          # FQDN of the OAuth2-Proxy Service - MUST match the real service/namespace
          service: oauth2-proxy.iam-staging.svc.cluster.local
          port: 4180
          includeRequestHeadersInCheck:
            - authorization
            - cookie
            - x-forwarded-host
            - x-forwarded-proto
            - x-forwarded-uri
          headersToUpstreamOnAllow:
            - authorization
            - cookie
            - path
            - x-auth-request-user
            - x-auth-request-email
            - x-auth-request-groups
            - x-auth-request-tier
            - x-auth-request-tenant
          headersToDownstreamOnDeny:
            - content-type
            - location
            - set-cookie
```

The manifest above is for Istio installed with `istioctl` (`IstioOperator`). With Helm, put the same `meshConfig` block into the values of the `istiod` chart.

A quick explanation of the three header groups:

- `includeRequestHeadersInCheck`: the client headers Envoy forwards with the check request. `cookie` is mandatory - it is how Envoy hands the user's session to OAuth2-Proxy; the `x-forwarded-*` headers let OAuth2-Proxy build correct redirect URLs (scheme, host) when it has to send the user to the login page.
- `headersToUpstreamOnAllow`: when the request is allowed, these headers are copied from OAuth2-Proxy's response into the request sent to the application. `authorization` is where the ID token travels - the foundation of Part 3. The `x-auth-request-*` headers (user, email, groups...) only appear if you also enable `set_xauthrequest = "true"` on OAuth2-Proxy; the config in this post does not, more on that in Part 2.
- `headersToDownstreamOnDeny`: when the request is denied, these headers are returned to the browser. Without `location` and `set-cookie`, the login redirect flow can never work - the browser would only receive an error page.

> **Note:** `service` must be the FQDN of the real Service, in the form `<service>.<namespace>.svc.cluster.local`. With a wrong namespace the gateway rejects every request and the Envoy log only says that `ext_authz` cannot connect. When you see that symptom, compare the FQDN in the mesh config with `kubectl get svc -A | grep oauth2-proxy` first.

## How the OIDC login flow works

Before verifying, let's look at what happens when a user logs in for the first time. At this point there is no mesh policy at all: the gateway simply forwards every `/oauth2/*` path to OAuth2-Proxy through `auth-route`.

{{< d2 src="oidc-login" alt="Sequence diagram: the browser calls /oauth2/start, is redirected to Keycloak to log in, returns to /oauth2/callback; oauth2-proxy exchanges the code plus PKCE verifier for tokens and sets the _oauth2_proxy cookie" caption="Authorization Code Flow + PKCE through OAuth2-Proxy. The session cookie is set on `.duynch.lab`, so every subdomain shares it." >}}

A few details worth noticing:

- **Step 3**: OAuth2-Proxy generates a random `code_verifier`, sends its SHA-256 hash as `code_challenge` together with `state`, and keeps what it needs to compare later in the `_oauth2_proxy_csrf` cookie.
- **Step 8**: the authorization code is only exchanged for tokens together with the right `code_verifier` *and* `client_secret` - someone sniffing the code in step 5 cannot use it.
- **Step 10**: by default OAuth2-Proxy stores the session in the cookie itself: the tokens (ID, access, refresh) are encrypted with `cookie_secret` and put into `_oauth2_proxy`. Keycloak tokens are long, so the cookie can exceed 4KB and get split into `_oauth2_proxy_0`, `_oauth2_proxy_1`... - keep that in mind when copying the cookie for `curl` tests.

## Verifying the login flow

The machine you test from must trust the internal CA that signed the `*.duynch.lab` certificate (or add `--cacert` to the `curl` commands below). Testing with `curl`, with no cookie at all:

```bash
$ curl -sI https://demo-app.duynch.lab/oauth2/start | head -2
HTTP/2 302
location: https://iam.duynch.lab/realms/demo-app/protocol/openid-connect/auth?client_id=istio-oauth2-proxy&code_challenge=...&code_challenge_method=S256&...
```

OAuth2-Proxy (through `auth-route`) sends the browser to Keycloak with a PKCE `code_challenge` - exactly as designed. After logging in as `alice` and landing back on the app, the browser devtools will show the `_oauth2_proxy` cookie on domain `.duynch.lab`. Copy the **whole** `Cookie` request header (Network tab → any request to `demo-app.duynch.lab`) into a variable and check the login state via the `/oauth2/auth` endpoint:

```bash
$ COOKIE='_oauth2_proxy=...'   # paste the full Cookie header from devtools

# With cookie (logged in)
$ curl -s -o /dev/null -w "%{http_code}\n" -H "Cookie: $COOKIE" \
    https://demo-app.duynch.lab/oauth2/auth
202

# Without cookie
$ curl -s -o /dev/null -w "%{http_code}\n" https://demo-app.duynch.lab/oauth2/auth
401
```

`202` is OAuth2-Proxy confirming a valid session, `401` means not logged in. In Part 2, Envoy will also ask OAuth2-Proxy on *every* request, but with the original path (for example `/`) instead of `/oauth2/auth`. With a valid session, OAuth2-Proxy answers `200` from its `static://200` upstream - and for Envoy, only `200` counts as "allow".

At this point the Identity foundation is ready: Keycloak issues identities (with the `early_access` claim in the ID token), OAuth2-Proxy holds a shared session for the whole `.duynch.lab` domain, and Istio knows about an external authorization provider. In the next part, we will *force* every request to the internal tools through this checkpoint.

---
References:
- https://oauth2-proxy.github.io/oauth2-proxy/configuration/overview
- https://istio.io/latest/docs/reference/config/security/authorization-policy/
- https://istio.io/latest/docs/tasks/security/authorization/authz-custom/
- https://www.keycloak.org/docs/latest/server_admin/#user-profile
- https://www.keycloak.org/documentation

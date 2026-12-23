# Moving keikobot.com DNS to Cloudflare

v1 needs it: `/tela` lives on `tela.keikobot.com`, and a Worker's custom domain only works in
a zone that is active at Cloudflare. Do it days before the release, not on the same day.

## Where things stand

The registrar and the current nameservers are GoDaddy's.

Before anything else, check in the Cloudflare dashboard that the zone is there and holds
every record below. On the Free plan Cloudflare deletes a zone that stays pending for 28
days, and a new zone may get other nameservers.

## Records that must exist before the switch

`cloudflare_records` in `main.yml` holds what the public DNS answered on 2026-12-22, and
`playbooks/dns.yml` writes it:

| Name | Type | Value | For |
|---|---|---|---|
| `keikobot.com` | A | `76.76.21.21` | the site, on Vercel |
| `www` | CNAME | `cname.vercel-dns.com` | the site, on Vercel |
| `api` | A | `vps_ip`, in the vault | webhooks, invite and metrics |
| `dashboard` | CNAME | `keikobot.grafana.net` | Grafana |
| `keikobot.com` | TXT | `google-site-verification=...` | Google Search Console |

All unproxied. Vercel ends TLS itself, and Cloudflare's proxy on top causes redirect loops
unless the SSL mode is Full (strict).

There was no MX, CAA or DMARC record. A public lookup finds only the names it asks for, so
export the GoDaddy zone and compare before switching.

`tela.keikobot.com` is not a record to create. It becomes the custom domain of the rooms
Worker, set in `rooms/wrangler.toml` of keiko-bot, and that needs the zone active here first.

## Order of operations

1. Export the full GoDaddy zone.
2. Add to `cloudflare_records` what the export has and the table does not, then run
   `playbooks/dns.yml`.
3. Lower the TTLs at GoDaddy and wait for the old ones to expire.
4. Change the nameservers at GoDaddy to the two the Cloudflare zone shows.
5. Wait for propagation, then verify: `dig +short NS keikobot.com` should return only
   Cloudflare, and `dig +short A api.keikobot.com` should still be the VPS.

## Only after that

Turning the proxy on for `api.keikobot.com` gives you WAF, and Cloudflare then terminates
TLS. The certbot certificate on the VPS keeps working as
the origin certificate under Full (strict) mode. Do this as a separate change, after the
migration is verified — not at the same time.

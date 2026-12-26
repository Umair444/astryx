#!/usr/bin/env bash
# https.sh: put this org on https. One Caddy container (docker, pinned, --restart unless-stopped, host network) in
# front of the observatory (:8090) and the federation gateway (:8845); both then bind 127.0.0.1, so plain http is
# reachable from this machine only. Run from the org's checkout: ./init.sh https [domain]
#
#   a domain       (the argument, else ASTRYX_DOMAIN in the front's settings: orgs.py front-env) whose DNS points here, ports 80 and 443 open: a real
#                  Let's Encrypt certificate, renewed by Caddy. ASTRYX_URL becomes https://<domain> (federation)
#   a public IP    and no domain: <ip with dashes>.sslip.io, a public name for the IP, so the same real certificate
#   neither        (a laptop, a LAN box, NAT): Caddy's own local certificate authority for this machine's names and
#                  LAN address. Encrypted, but browsers warn until they trust that authority; ASTRYX_URL is left alone
#                  (a NAT org federates through a relay, docs/federation.md)
#
# Paths: /astryx/*, /.well-known/agent-card.json and their /o/<org>/ forms are the gateway's; everything else is the
# observatory's. Idempotent: run it again after changing the domain. Secrets are never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
say() { echo -e "\033[36m[astryx]\033[0m $*"; }
die() { echo -e "\033[31m[astryx]\033[0m $*" >&2; exit 1; }
[ -x venv/bin/python ] || die "no venv here: run ./init.sh first"
ENVF=$(venv/bin/python src/astryx/orgs.py front-env) || die "this host's front has no settings file (said above)"   # one front per host
CADDYFILE="$PWD/var/https/Caddyfile"         # org-home: the host's, as its container is
CADDY_IMAGE=caddy:2.10.2
NAME=astryx-caddy
[ -f "$ENVF" ] || die "$ENVF is missing: run ./init.sh first"
command -v docker >/dev/null || die "docker missing (the org's postgres needs it too)"
envget() { grep "^$1=" "$ENVF" 2>/dev/null | tail -1 | cut -d= -f2- || true; }
envset() {  # in place (the file keeps its inode, owner and ACLs); one line per key
  python3 - "$ENVF" "$1" "$2" <<'PY'
import sys
envf, k, v = sys.argv[1:]
with open(envf, "r+") as f:
    lines = [l for l in f.read().splitlines() if not l.startswith(k + "=")]
    lines.append(f"{k}={v}")
    f.seek(0); f.write("\n".join(lines) + "\n"); f.truncate()
PY
}

domain=${1:-$(envget ASTRYX_DOMAIN)}
domain=${domain#https://}; domain=${domain#http://}; domain=${domain%%/*}
mode=public
if [ -z "$domain" ]; then
  # a public IPv4 on one of this machine's own interfaces (a VM with a public address): its sslip.io name
  addrs=$(ip -4 -o addr show scope global 2>/dev/null | awk '{split($4, a, "/"); print a[1]}' || true)
  ip=""
  for a in $addrs; do
    [[ $a =~ ^(10\.|127\.|169\.254\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.) ]] \
      || { ip=$a; break; }
  done
  if [ -n "$ip" ]; then domain="${ip//./-}.sslip.io"; else mode=internal; fi
fi
if [ "$mode" = public ]; then
  [[ $domain =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$ ]] \
    || die "'$domain' is not a domain name"
  sites=$domain
  tls=""
  email=$(envget ASTRYX_TLS_EMAIL)
else
  lan=$(ip -4 -o addr show scope global 2>/dev/null | awk '$2 !~ /^(docker|br-|veth)/ && !n++ {split($4, a, "/"); print a[1]}' || true)
  sites="https://localhost, https://$(hostname -s | tr 'A-Z' 'a-z')${lan:+, https://$lan}"
  tls="tls internal"
  email=""
fi

mkdir -p "${CADDYFILE%/*}"
cat > "$CADDYFILE" <<EOF
# written by scripts/https.sh ($mode); edit the domain with ./init.sh https <domain>, not here
{
	${email:+email $email}
	servers {
		trusted_proxies static private_ranges
	}
}

$sites {
	$tls
	encode zstd gzip
	header Strict-Transport-Security "max-age=31536000"
	@gateway path_regexp ^/(o/[^/]+/)?(astryx/|s/|\.well-known/agent-card\.json$)
	handle @gateway {
		reverse_proxy 127.0.0.1:8845
	}
	handle {
		reverse_proxy 127.0.0.1:8090
	}
}
EOF

for p in 80 443; do
  taken=$(ss -ltnH "sport = :$p" 2>/dev/null || true); ours=$(docker ps -q --filter "name=^$NAME$" 2>/dev/null || true)
  if [ -n "$taken" ] && [ -z "$ours" ]; then
    die "port $p is taken by something else on this machine: free it, or put that server in front instead"
  fi
done
say "https: $mode, serving $sites (Caddy $CADDY_IMAGE)"
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --restart unless-stopped --network host \
  -v "$CADDYFILE:/etc/caddy/Caddyfile:ro" -v astryx-caddy-data:/data -v astryx-caddy-config:/config \
  "$CADDY_IMAGE" >/dev/null

envset ASTRYX_BIND 127.0.0.1
if [ "$mode" = public ]; then
  envset ASTRYX_DOMAIN "$domain"
  if [ "$ENVF" != "$PWD/.env" ]; then   # org-home: which file is this host's front's: in a cog, never an org's
    say "in a cog each org's public address is its own: set ASTRYX_URL=https://$domain/o/<org> in that org's .env"
  elif [ -z "$(envget ASTRYX_RELAY)" ]; then envset ASTRYX_URL "https://$domain"; fi
fi

# the proof: the observatory answers through Caddy (a public certificate can take a minute to be issued)
host=${domain:-localhost}
ok=""
for _ in $(seq 1 45); do
  code=$(curl -sk -o /dev/null --resolve "$host:443:127.0.0.1" -w '%{http_code}' "https://$host/" || true)
  if [[ $code =~ ^(200|30[0-9]|401)$ ]]; then
    ok=1; break
  fi
  sleep 2
done
[ -n "$ok" ] || die "Caddy doesn't answer on https://$host yet: docker logs $NAME"

say "https is up: https://$host"
[ "$mode" = internal ] && say "  a local certificate: browsers warn until they trust Caddy's root (docker exec $NAME caddy trust" \
  "prints how); a domain (./init.sh https <domain>) gets a real one"
./init.sh units >/dev/null 2>&1 || say "units: not regenerated here (a cog writes its front's units in its own run)"
say "next (sudo, once): the observatory and the gateway move to 127.0.0.1 (plain http no longer leaves this machine):"
say "  sudo $PWD/scripts/deploy.sh units && sudo systemctl restart astryx-observatory astryx-gateway"

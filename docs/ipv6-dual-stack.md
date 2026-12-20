# Dual-Stack IPv6 on NanoPi R3S (OpenWrt 25.12.x)

Zero-secret reference for the leak-free dual-stack IPv6 setup applied on the NanoPi R3S (`fw4` + `odhcpd` + `Nikki/Mihomo` TPROXYv6).

## Architecture

- **WAN (`wan6`)**: `proto='dhcpv6'`, `reqaddress='try'`, `reqprefix='auto'`, `norelease='1'`, `peerdns='0'`.
- **Kernel RA handling**: `net.ipv6.conf.eth0.accept_ra = 2` (persisted in `/etc/sysctl.d/99-r3s-perf.conf`) so the WAN interface continues accepting ISP Router Advertisements while `net.ipv6.conf.all.forwarding = 1` is active for Tailscale exit-node routing.
- **LAN (`dhcp.lan`)**: `ra='server'`, `dhcpv6='server'`, `ra_flags='other-config'`, `ra_slaac='1'`, `ra_dns='1'` (advertises router DNS only; never ISP DNS).
- **Firewall (`fw4`)**:
  - `wan` zone keeps `input='REJECT'`, `forward='REJECT'`, and **no `masq6`** (native global IPv6).
  - `Allow-ICMPv6-Forward` restricted to essential types: `echo-request`, `echo-reply`, `destination-unreachable`, `packet-too-big`, `time-exceeded`, `parameter-problem`.
  - `Block-LAN-DoT`: `tcp udp 853` (`lan -> wan`, dual-stack) `REJECT`.
  - `Block-LAN-DoH-IPs` & `Block-LAN-DoH-IPs6`: `tcp udp 443` (`lan -> wan`) `REJECT` for public DoH resolver IPv4/IPv6 ranges.
- **Nikki/Mihomo (`TPROXYv6`)**:
  - `nikki.proxy.ipv6_proxy='1'`, `nikki.proxy.ipv6_dns_hijack='1'`, `nikki.mixin.ipv6='1'`.
  - `dns_ipv6` is **gated** on every active exit node in `PROXY` passing an IPv6 egress probe (`v6.ident.me` / `ipv6.google.com`). When one or more nodes are IPv4-only, keep `nikki.mixin.dns_ipv6='0'` to avoid Happy-Eyeballs stalls on proxied domains while still protecting literal IPv6 traffic via `TPROXYv6` + `fw4`.
  - LAN-scoped DoH/DoT `REJECT` rules in `mixin.yaml` use prefix-independent dual-stack matching: `(OR,((SRC-IP-CIDR,10.13.37.0/24),(SRC-IP-CIDR,2000::/3),(SRC-IP-CIDR,fc00::/7)))`, because TPROXY intercepts LAN traffic before `fw4 forward_lan`.
  - Keep any upstream VPN node IPv6 `/128` addresses in `nikki.proxy.reserved_ip6` (Tailscale ULA is already covered by `fc00::/7`).

## Verification Checklist

```sh
# 1. Confirm delegated prefix & default route
ifstatus wan6
ip -6 route show default

# 2. Confirm Nikki IPv6 sets & routing table
nft list set inet nikki dns_hijack_nfproto
nft list set inet nikki proxy_nfproto
ip -6 rule show | grep fwmark
ip -6 route show table 80

# 3. Confirm tight fw4 inbound policy
nft list chain inet fw4 forward_wan

# 4. From a LAN host: verify hardcoded IPv6 DNS hijack & DoH/DoT blocking
nslookup youtube.com 2001:4860:4860::8888
curl -sS --max-time 3 https://[2001:4860:4860::8888]/dns-query
curl -sS --max-time 3 https://[2620:fe::fe]:853/
```

## Enabling Full `dns_ipv6` (`AAAA` / `fake-ip6`)

Once every active node in the primary `PROXY` group passes IPv6 egress:

1. Add `fake-ip-range6: fdfe:dcba:9876::/64` in `/etc/nikki/mixin.yaml` (validated with `mihomo -t`).
2. Set `uci set nikki.mixin.dns_ipv6='1' && uci set nikki.mixin.fake_ip6_range='fdfe:dcba:9876::/64' && uci commit nikki && /etc/init.d/nikki restart`.
3. Re-verify `AAAA` records for proxied domains return `fdfe:dcba:9876::`, direct dual-stack sites return real IPv6, and local overrides return no public `AAAA` record.

> **Status:** Active (`dns_ipv6='1'`, `fake-ip-range6: fdfe:dcba:9876::/64`) after all upstream `PROXY` exit nodes passed live IPv6 egress probes.

## Rollback

Before modifying a live router, back up `/etc/config/{network,dhcp,firewall,nikki}` and `/etc/nikki/mixin.yaml` to `/tmp/ipv6-rollback/`. To revert to IPv4-only:

```sh
/tmp/ipv6-rollback/rollback.sh
```

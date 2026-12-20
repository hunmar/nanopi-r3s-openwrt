## Why

The ISP delegates an IPv6 prefix on WAN (`eth0`), yet IPv6 is currently disabled on both `wan6` and LAN (`dhcp.lan.ra='disabled'`, `dhcp.lan.dhcpv6='disabled'`, `nikki.proxy.ipv6_proxy='0'`, `nikki.proxy.ipv6_dns_hijack='0'`, `nikki.mixin.dns_ipv6='0'`). Naively flipping IPv6 on risks four real failures:

1. **DPI / geo-bypass leaks over IPv6**: clients prefer AAAA (`Happy Eyeballs`) and bypass IPv4-only proxy rules, exposing proxied domains directly via the ISP IPv6 prefix.
2. **DNS / DoH / DoT leaks over IPv6**: current `block_lan_doh_ips` and LAN-scoped `nikki-rules` only cover IPv4 addresses (`SRC-IP-CIDR` IPv4); clients with global IPv6 could bypass port-53 hijacking via IPv6 DoH endpoints.
3. **Broken connections on IPv4-only proxy exits**: returning `AAAA` / `fake-ip6` records when the active upstream proxy node lacks IPv6 egress causes stalls or TLS failures.
4. **Inbound exposure of LAN hosts**: unlike IPv4 NAT, ISP-delegated global IPv6 addresses are directly routable unless `fw4` rejects unsolicited inbound WAN→LAN forwarding and keeps ICMPv6 narrow.

## What Changes

- **Safe WAN6 probe before LAN exposure**: enable `wan6` (`proto=dhcpv6`, `reqprefix=auto`, `peerdns=0`, `norelease=1`) with `net.ipv6.conf.eth0.accept_ra=2` while keeping `dhcp.lan.ra`/`dhcpv6` disabled until prefix size, default route, and `ip6tables`/`nft` forwarding are verified.
- **Dual-stack LAN addressing (zero ISP DNS leak)**: enable SLAAC/RA (and stateless DHCPv6 `other-config` or SLAAC+RDNSS) on `br-lan` (`ip6assign=64`), advertising only the router's own IPv6 DNS (`ra_dns=1`, `wan6.peerdns=0`).
- **Nikki/Mihomo IPv6 transparent proxy (`TPROXYv6` + `fake-ip6`)**:
  - Enable `ipv6_dns_hijack='1'` and `ipv6_proxy='1'` in Nikki UCI.
  - Configure `dns.fake-ip-range6` (ULA prefix, e.g. `fdfe:dcba:9876::/64`) and keep `dns.ipv6` aligned with verified upstream proxy-node IPv6 capability (`false` unless every active node in the primary `PROXY` group passes IPv6 egress verification).
  - Add any upstream VPN node IPv6 `/128` addresses to `nikki.proxy.reserved_ip6` (alongside existing `fc00::/7`, `fe80::/10`, `ff00::/8`, etc.).
- **Dual-stack DNS / DoT / DoH leak closure**:
  - Extend `fw4` `Block-LAN-DoH-IPs` to also reject known public **IPv6** DoH endpoints on `TCP/UDP 443` from `lan` → `wan` (keeping `Block-LAN-DoT` on `TCP/UDP 853` for both families).
  - Replace IPv4-only `SRC-IP-CIDR` LAN scoping in Mihomo `nikki-rules` DoH/DoT blocks with interface/dual-stack matching so LAN IPv6 clients cannot bypass them.
  - Guarantee local DNS override domains (e.g. IoT/smart-home hijack entries) do not return real public `AAAA` records.
- **Strict IPv6 firewall hardening**: keep `wan` zone `input='REJECT'` and `forward='REJECT'`, verify `Allow-ICMPv6-Forward` restricts forwarding to required ICMPv6 types only, and do NOT enable `masq6` (no IPv6 NAT for native global addresses).
- **Automated rollback & verification helper**: provide a testable verification script and explicit rollback procedure (single command reverts `wan6`, LAN RA, Nikki IPv6, and restores backed-up configs without touching IPv4 or the Tailscale recovery path).
- **Docs & overlay sync**: record the validated, zero-secret IPv6 firewall/sysctl defaults and verification runbook in `hunmar/nanopi-r3s-openwrt` without committing any secrets or ISP-specific identifiers.

## Capabilities

### New Capabilities
- `dual-stack-ipv6-rollout`: Staged, leak-free, rollback-safe dual-stack IPv6 enablement on NanoPi R3S (`OpenWrt 25.12.x`, `fw4`, `Nikki/Mihomo` TPROXYv6) with upstream exit-node capability gating and zero IPv6 DNS/DoH/DPI leaks.

### Modified Capabilities
- None (existing `image-builder`, `luci-gh-updater`, `router-overlay`, and `upstream-automation` specs remain valid; any non-secret sysctl/fw defaults land as a minimal overlay sync only after live verification).

## Non-Goals

- Exposing LAN servers or Docker containers directly to the public IPv6 internet (inbound `wan → lan` forwarding remains `REJECT`).
- Enabling IPv6 NAT (`masq6`) on `wan`.
- Automatically turning on `accept_ra` on hypervisors/NAS hosts with Docker bridges (remains an explicit opt-in after router LAN IPv6 passes all tests).
- Rotating or modifying Tailscale credentials, VPN subscriptions, or `tailscale-proxy` IPv4 recovery behavior.
- Replacing `custom_proxy.yaml` or changing IPv4 DoH/ECS behavior established in the current Nikki configuration.

## Impact

- Live router (`OpenWrt 25.12.7`, `fw4`, `odhcp6c`, `odhcpd`, `dnsmasq`, `nikki`/`mihomo`).
- Router persistent config: `/etc/config/network`, `/etc/config/dhcp`, `/etc/config/firewall`, `/etc/config/nikki`, `/etc/nikki/mixin.yaml`, `/etc/sysctl.d/99-r3s-perf.conf`.
- Repo `/root/nanopi-r3s-openwrt`: OpenSpec docs, optional zero-secret sysctl/runbook/verification tests (`scripts/check_secrets.py` must stay at 0 findings).
- Zero impact on IPv4 connectivity or Tailscale recovery path (`tailscale-proxy` on `127.0.0.1:7899`).

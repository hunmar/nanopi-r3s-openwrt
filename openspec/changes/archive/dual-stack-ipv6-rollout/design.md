## Architecture Overview

```text
ISP (DHCPv6-PD + RA, eth0, accept_ra=2)
  │
  ▼
NanoPi R3S (OpenWrt 25.12.7, fw4, no masq6)
  ├─ wan6: proto=dhcpv6, reqprefix=auto, peerdns=0, norelease=1
  ├─ fw4: wan input=REJECT, forward=REJECT, Block-LAN-DoT (853), Block-LAN-DoH-IPs (v4+v6 :443)
  ├─ dnsmasq: noresolv=1 -> 127.0.0.1#1053 (Nikki), overrides suppress AAAA
  ├─ odhcpd: RA/SLAAC on br-lan (ip6assign=64, ra_dns=1 -> router IPv6 only)
  └─ Nikki/Mihomo (TPROXYv4 + TPROXYv6 on :7892, fwmark 0x80/0xFF, table 80)
       ├─ ipv6_proxy=1, ipv6_dns_hijack=1
       ├─ fake-ip-range6: fdfe:dcba:9876::/64 (via nikki-dummy)
       ├─ reserved_ip6: link-local, fc00::/7 (Tailscale), multicast, + VPN node IPv6 /128
       └─ dns.ipv6: GATED on all active PROXY nodes passing IPv6 egress probe
```

## Key Findings from Pre-Flight Exploration

1. **Router packages & kernel are already ready**: `odhcp6c`, `odhcpd-ipv6only`, `luci-proto-ipv6`, `kmod-nf-tproxy`, `nf_tproxy_ipv6`, `nft_socket`, `nf_reject_ipv6`, `nft_fib_ipv6` are already installed/loaded on OpenWrt `25.12.7`.
2. **Existing UCI scaffolding already present**:
   - `network.wan6` exists (`proto=dhcpv6`, `reqaddress=try`, `reqprefix=auto`, `norelease=1`, `peerdns=0`, `disabled=1`).
   - `network.lan` already has `ip6assign='64'`, `ip6hint='5'`.
   - `nikki` `hijack.ut` and `/etc/init.d/nikki` natively support `ipv6_proxy=1`, `ipv6_dns_hijack=1`, `ip -6 route add local default dev lo table 80`, `ip -6 rule fwmark 0x80/0xff table 80`, and `nikki-dummy` routing for `fake-ip-range6`.
3. **Critical gotcha — `accept_ra` vs `forwarding=1`**:
   - Current router has `net.ipv6.conf.all.forwarding=1` (for Tailscale exit node) and `net.ipv6.conf.eth0.accept_ra=0`.
   - When `forwarding=1`, Linux ignores Router Advertisements on `eth0` unless `net.ipv6.conf.eth0.accept_ra=2` (or `odhcp6c` sets the route explicitly). Setting `accept_ra=2` strictly on `eth0` (`wan`) avoids losing the IPv6 default route on renewal while keeping `br-lan` `accept_ra=0`.
4. **Critical gotcha — mixed IPv6 exit capability across proxy nodes**:
   - Verified `BC` (NL) has global IPv6 and Xray `routing.domainStrategy=IPOnDemand` / `freedom` outbound `None` (dual-stack OK).
   - `Perkele-FI` (currently selected by `PROXY` URLTest) could NOT be inspected over SSH (no key access); its IPv6 egress MUST be tested dynamically through the proxy before setting `dns.ipv6=true`.
   - **Safe fallback**: if any node lacks IPv6 egress, keep `dns.ipv6=false` (clients get `A` / `fake-ip4` for proxied domains and never stall) while still enabling `ipv6_proxy=1` + `ipv6_dns_hijack=1` + `fw4` IPv6 leak blocks so literal IPv6 / direct connections stay safe!
5. **Critical gotcha — dynamic IPv6 prefix vs static `SRC-IP-CIDR`**:
   - Current `nikki-rules` LAN DoH blocks match `SRC-IP-CIDR,10.13.37.0/24`. Global ISP IPv6 prefixes are dynamic, so IPv6 DoH blocking MUST live primarily in `fw4` (`src='lan'`, `dest='wan'`, matching interface zone regardless of prefix) with both IPv4 and IPv6 resolver lists, plus `DST-PORT,853` across both families.
6. **Sausage / Docker isolation**:
   - Sausage `br0` currently has `net.ipv6.conf.br0.accept_ra=0`, so enabling RA on `br-lan` will NOT auto-expose Sausage or its Docker containers to the public IPv6 internet. Enabling IPv6 on Sausage stays an explicit opt-in non-goal.

## Design Tradeoffs

| Decision | Choice | Why |
|---|---|---|
| LAN addressing | SLAAC (`ra='server'`, `ra_flags='other-config'`, `ra_dns='1'`) + stateless DHCPv6 (`dhcpv6='server'`, `ra_slaac='1'`, `ra_default='1'`) | Works identically across iOS, Android, macOS, Linux, Windows (Android ignores stateful DHCPv6!). |
| IPv6 NAT | **No `masq6`** | Native global IPv6 + stateful `fw4` `forward=REJECT` keeps PMTU/QUIC/Tailscale clean and avoids NATv6 complexity. |
| Proxied `AAAA` handling | Gated on live exit-node probe | Zero Happy-Eyeballs stalls on IPv4-only nodes; zero IPv6 bypass when all nodes support v6. |
| DoH blocking over IPv6 | `fw4` `lan → wan` zone rules for both v4 and v6 IPs + `:853` | Survives `nikki` restarts and dynamic ISP prefix changes; zero hardcoded ISP prefix. |
| Rollback safety | Pre-change tarball + single rollback script on router `/tmp/` before mutating anything | Guarantees instant recovery even if ISP drops PD or an edge case appears. |

## Risks & Mitigations

- **ISP returns only `/64` (no PD for LAN)**: Task 1 probes `ifstatus wan6` BEFORE touching LAN. If ISP offers only `/64` address (no prefix), stop and ask the user whether to enable `ra=relay`/`ndp` or keep IPv6 off — do NOT improvise ND-proxy silently.
- **TPROXYv6 route loop for proxy node IPv6**: Add any discovered proxy-node IPv6 `/128` to `nikki.proxy.reserved_ip6` (Tailscale ULA `fd7a:115c:a1e0::/48` is already covered by `fc00::/7`).
- **MTU / PMTU blackhole**: Verify `Allow-ICMPv6-Forward` allows `packet-too-big` and keep `mtu_fix=1` on `wan`.
- **iOS Private Relay / Android Private DNS**: Port `853` blocked on both families forces clean fallback to router DNS.
- **Local IoT override (`api.eu-pet.com`)**: Test `nslookup -type=AAAA api.eu-pet.com 10.13.37.1` explicitly; must return no upstream AWS IPv6 address.

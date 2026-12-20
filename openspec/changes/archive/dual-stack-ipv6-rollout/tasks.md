## Tasks

- [x] **1.1 Pre-flight backup & safe WAN6 DHCPv6-PD probe (LAN still isolated)**
  - Back up live `/etc/config/{network,dhcp,firewall,nikki}`, `/etc/nikki/mixin.yaml`, and `/etc/sysctl.d/` to `/tmp/ipv6-rollback/` on the router.
  - Probe `wan6` (`proto=dhcpv6`, `reqprefix=auto`, `peerdns=0`, `norelease=1`) with `net.ipv6.conf.eth0.accept_ra=2` while keeping `dhcp.lan.ra='disabled'` and `dhcp.lan.dhcpv6='disabled'`.
  - Verify `ifstatus wan6` reports `up: true`, inspect delegated `ipv6-prefix` length (`/56`, `/60`, `/64`, or none), verify default IPv6 route via `eth0`, and verify `curl -6 https://api6.ipify.org` from the router.
  - **Gate**: if ISP provides no delegated prefix (`< /64` or `/64`-only without PD), stop and escalate via `needs_input` before modifying LAN.

- [x] **1.2 Probe active PROXY exit nodes for IPv6 egress capability** `[deps: 1.1]`
  - Check IPv6 egress through each node in `homeops-3xui` / `PROXY` (without breaking active LAN traffic) and record which nodes support outbound IPv6.
  - Record any node IPv6 `/128` addresses needed for `nikki.proxy.reserved_ip6` (never commit node IPs/secrets to the public repo).
  - Decide `dns_ipv6` mode strictly per spec (`1` only if all active `PROXY` nodes pass IPv6 egress; otherwise `0`).

- [x] **1.3 Harden fw4 IPv6 rules & dual-stack DoH/DoT blocking** `[deps: 1.1]`
  - Confirm `firewall.@zone[wan]` keeps `input='REJECT'`, `forward='REJECT'`, and no `masq6`.
  - Audit and tighten `Allow-ICMPv6-Forward` to essential ICMPv6 types only (`echo-request`, `echo-reply`, `destination-unreachable`, `packet-too-big`, `time-exceeded`, `parameter-problem`).
  - Add `firewall.block_lan_doh_ips6` (`family='ipv6'`, `src='lan'`, `dest='wan'`, `proto='tcp udp'`, `dest_port='443'`, `target='REJECT'`) covering major public IPv6 DoH endpoints (`Google`, `Cloudflare`, `Quad9`, `Yandex`, `AdGuard`, `OpenDNS`, `NextDNS`).
  - Keep `block_lan_dot` (`tcp udp 853`, dual-stack) and verify `fw4` reload produces zero errors.

- [x] **1.4 Enable Nikki TPROXYv6, `ipv6_dns_hijack`, and gated `fake-ip6`** `[deps: 1.2, 1.3]`
  - Add `nikki-dummy` / `fake-ip-range6: fdfe:dcba:9876::/64` if `dns_ipv6='1'` (or keep `dns_ipv6='0'` if any node lacks IPv6 egress).
  - Set `nikki.proxy.ipv6_proxy='1'`, `nikki.proxy.ipv6_dns_hijack='1'`, and append any proxy node IPv6 `/128` entries to `nikki.proxy.reserved_ip6`.
  - Update `mixin.yaml` only after `mihomo -t` dry-run passes; confirm `nft list table inet nikki` contains IPv6 `lan_dns_hijack` and `tproxy` rules plus `ip -6 rule` / `ip -6 route show table 80`.

- [x] **1.5 Enable LAN SLAAC/RA + stateless DHCPv6 (router-only DNS)** `[deps: 1.3, 1.4]`
  - Configure `dhcp.lan`: `ra='server'`, `dhcpv6='server'` (stateless/SLAAC-friendly `ra_flags='other-config'`), `ra_slaac='1'`, `ra_dns='1'`, verifying `dnsmasq` advertises only the router address and never ISP DNS.
  - Reload `odhcpd`, `dnsmasq`, and `network`; confirm `br-lan` holds a global `/64` prefix from the ISP delegation while Sausage (`br0` `accept_ra=0`) remains unaffected unless explicitly opted in.

- [x] **1.6 Live dual-stack leak, bypass & regression verification** `[deps: 1.5]`
  - Run `tcpdump -i eth0 'port 53 or port 853'` while testing hardcoded IPv4/IPv6 DNS queries (`8.8.8.8`, `2001:4860:4860::8888`, `2606:4700:4700::1111`) — verify `0` leaked packets on WAN.
  - Verify IPv6 DoT (`:853`) and public IPv6 DoH (`:443`) are rejected from LAN.
  - Verify local overrides (`api.eu-pet.com`, `use-application-dns.net`) return no public `AAAA` records.
  - Verify `google.com`, `youtube.com`, `chatgpt.com`, `github.com` do not leak ISP IPv6 prefix (`cdn-cgi/trace` `ip=`/`loc=` matches `PROXY`), direct non-proxied dual-stack works, and `Tailscale` + `petkit-hacks` remain healthy.
  - Trigger rollback script immediately if any check fails.

- [x] **1.7 Sync minimal zero-secret defaults, docs & tests into `hunmar/nanopi-r3s-openwrt`** `[deps: 1.6]`
  - Add `net.ipv6.conf.eth0.accept_ra = 2` (or hotplug guard) to `files/etc/sysctl.d/99-r3s-perf.conf` and document the IPv6 architecture + rollback runbook in `docs/ipv6-dual-stack.md`.
  - Add regression tests in `tests/` and verify `python3 scripts/check_secrets.py` (0 findings) and full `pytest` suite pass.
  - Run `openspec_validate(workdir='/root/nanopi-r3s-openwrt', target='dual-stack-ipv6-rollout', strict=True)` before archiving.

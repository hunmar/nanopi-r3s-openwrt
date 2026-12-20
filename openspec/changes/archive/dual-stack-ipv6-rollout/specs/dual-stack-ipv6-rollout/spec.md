# Dual-Stack IPv6 Rollout (Leak-Free & Failsafe)

## ADDED Requirements

### Requirement: Staged WAN6 Acquisition Without Premature LAN Exposure
The system SHALL acquire and validate an ISP IPv6 prefix and default route on WAN (`eth0` / `wan6`) while LAN IPv6 advertisements (`ra`, `dhcpv6`) remain disabled, preventing any client from receiving broken IPv6 connectivity during discovery.

#### Scenario: WAN6 DHCPv6-PD probe with LAN isolated
- **WHEN** `wan6` is enabled with `proto='dhcpv6'`, `reqaddress='try'`, `reqprefix='auto'`, `norelease='1'`, `peerdns='0'`, and `net.ipv6.conf.eth0.accept_ra='2'`
- **AND** `dhcp.lan.ra='disabled'` and `dhcp.lan.dhcpv6='disabled'` remain set
- **THEN** `ifstatus wan6` reports `up: true`, a non-empty `ipv6-prefix` (size recorded, e.g. `/56`, `/60`, or `/64`), and a valid IPv6 default route via `eth0`
- **AND** no global IPv6 address or ISP DNS server is advertised on `br-lan`
- **AND** IPv4 traffic and the Tailscale recovery channel remain unaffected

### Requirement: Upstream Proxy-Node IPv6 Capability Gate
The system SHALL gate `dns.ipv6` (`AAAA` resolution) on live IPv6 egress verification across active nodes in the `PROXY` group so clients never receive `AAAA` / `fake-ip6` records routed to an IPv4-only exit node.

#### Scenario: All active PROXY nodes support IPv6 egress
- **WHEN** every active node in the primary `PROXY` group successfully completes an IPv6 HTTPS probe (e.g. `api6.ipify.org` returning a global IPv6 address)
- **THEN** `nikki.mixin.dns_ipv6` MAY be enabled (`1`) with `fake-ip-range6` set to a ULA `/64` prefix (e.g. `fdfe:dcba:9876::/64`)
- **AND** proxied domains resolve to `fake-ip6` inside `fake-ip-range6` and route cleanly through `PROXY` over IPv6

#### Scenario: One or more active PROXY nodes lack IPv6 egress
- **WHEN** at least one active node in `PROXY` fails the IPv6 HTTPS egress probe or lacks IPv6 outbound support
- **THEN** `nikki.mixin.dns_ipv6` MUST remain `0` (or `filter-aaaa` MUST suppress `AAAA` for proxied domains) while `ipv6_proxy='1'` and `ipv6_dns_hijack='1'` stay enabled
- **AND** direct ISP IPv6 remains usable for native dual-stack sites without stalling Happy Eyeballs on proxied domains

### Requirement: Zero DNS, DoT, and DoH Leaks Over IPv6
The system SHALL enforce the same DNS hijacking and encrypted-DNS blocking guarantees over IPv6 as over IPv4, with zero plaintext port-53/853 traffic on WAN and zero bypass of local DNS overrides via `AAAA` records.

#### Scenario: Hardcoded IPv6 port-53 query from LAN is hijacked
- **WHEN** a LAN client queries a hardcoded public IPv6 DNS server (e.g. `2001:4860:4860::8888` or `2606:4700:4700::1111`) on port `53`
- **THEN** `nftables` `lan_dns_hijack` redirects the query to Nikki DNS (`:1053`)
- **AND** `tcpdump -i eth0 'port 53 or port 853'` captures `0` plaintext/DoT packets originating from LAN

#### Scenario: Public IPv6 DoH and DoT endpoints are blocked from LAN
- **WHEN** a LAN client connects to TCP/UDP port `853` or TCP/UDP port `443` of known public IPv6 DoH resolver IPs (`2001:4860:4860::8888`, `2001:4860:4860::8844`, `2606:4700:4700::1111`, `2606:4700:4700::1001`, `2620:fe::fe`, `2620:fe::9`, `2a02:6b8::feed:0ff`, `2a10:50c0::ad1:ff`, `2a10:50c0::ad2:ff`, `2620:119:35::35`, `2a07:a8c0::/48`, `2a07:a8c1::/48`)
- **THEN** `fw4` rejects the packet on `lan → wan` regardless of dynamic ISP prefix changes
- **AND** the existing LAN IPv4 exception for the designated IoT DNS helper host (`cloudflare-dns.com`) remains functional

#### Scenario: Local DNS overrides do not leak public AAAA records
- **WHEN** a LAN client sends an `AAAA` query for a locally overridden hostname (such as an IoT cloud redirect or Firefox DoH canary `use-application-dns.net`)
- **THEN** the router returns no public upstream `AAAA` record (`NODATA` or `NXDOMAIN`)

### Requirement: Dual-Stack Firewall Hardening Without IPv6 NAT
The system SHALL protect LAN clients assigned globally routable IPv6 addresses using stateful `fw4` rules without enabling IPv6 masquerading (`masq6`).

#### Scenario: Unsolicited inbound WAN IPv6 traffic is rejected
- **WHEN** `wan6` is active and LAN clients hold global IPv6 addresses
- **THEN** `firewall.@zone[wan]` enforces `input='REJECT'`, `forward='REJECT'`, and no `masq6`
- **AND** `Allow-ICMPv6-Forward` permits only essential ICMPv6 message types (`echo-request`, `destination-unreachable`, `packet-too-big`, `time-exceeded`, `parameter-problem`, `echo-reply`) rather than blanket ICMPv6 forwarding
- **AND** `nikki.proxy.reserved_ip6` excludes link-local, ULA (`fc00::/7`, covering Tailscale), multicast, documentation ranges, and any VPN exit-node IPv6 `/128` addresses from TPROXY hijacking

### Requirement: Automated Verification and Single-Step Rollback
The system SHALL ship with repeatable IPv6 verification checks and a single-step rollback procedure that restores the pre-change IPv4-only state without losing network or Tailscale access.

#### Scenario: Rollback triggered after any failed acceptance check
- **WHEN** any post-change check fails (missing PD prefix, DNS/DoH leak on WAN, stalled proxied HTTPS, broken local override, or Tailscale regression)
- **THEN** executing the rollback restores backed-up `/etc/config/{network,dhcp,firewall,nikki}` and `/etc/nikki/mixin.yaml`
- **AND** disables `wan6`, `dhcp.lan.ra`, `dhcp.lan.dhcpv6`, `nikki.proxy.ipv6_proxy`, and `nikki.proxy.ipv6_dns_hijack`
- **AND** reloads `network`, `odhcpd`, `dnsmasq`, `firewall`, and `nikki` cleanly with IPv4 and Tailscale recovery verified healthy

### Requirement: Zero-Secret Persistence in Repository Overlay
The repository overlay and OpenSpec artifacts SHALL contain zero secrets, credentials, private NextDNS IDs, subscription URLs, or ISP-specific public IP addresses.

#### Scenario: Secret scan passes on all added artifacts
- **WHEN** `python3 scripts/check_secrets.py` is run on `/root/nanopi-r3s-openwrt`
- **THEN** it exits `0` with `0` findings

# Glossary (EN ↔ 中文)

| Term | 中文 | Meaning |
|---|---|---|
| Host / node | 母鸡 / 宿主机 | The rented VPS or dedicated server that runs containers |
| Container / instance | 小鸡 / 容器 | An Incus system container sold or used as a small VPS |
| NAT VPS | NAT 鸡 | A container with no own public IPv4; it gets an SSH port + a port block on the host IP |
| Split | 切鸡 / 开小鸡 | Dividing a host into containers |
| Route / line | 线路 | The network path quality to China: CN2 GIA, 9929 (CU premium), CMIN2 (CM premium), IPLC/IEPL (private lines), SoftBank, IIJ… |
| Grace period | 宽恕期 | Days after expiry when the container keeps running |
| Freeze | 冻结 | The container is stopped/frozen but kept; renewal restores it |
| Destroy | 销毁 | The container and its data are deleted |
| Probe | 探针 | A monitoring agent + status page (Nezha, Komari) |
| Panel | 面板 | A web control panel (3X-UI, 1Panel, OneClickVirt…) |
| Relay | 中转 | A forwarder in front of a proxy node (GOST, realm, IPLC entry) |
| Seller | 商家 | A host owner who lists capacity on the marketplace |
| Commission | 佣金 / 抽成 | The platform fee on each sale |
| Escrow / hold | 冻结期结算 / 押款 | Seller earnings held before they become withdrawable |
| Subscription link | 订阅链接 | A URL clients poll for node configs (Clash/Mihomo/sing-box) |
| REALITY / Vision | — | The Xray TLS-camouflage transport for VLESS |
| HY2 | Hysteria 2 | A QUIC-based UDP proxy protocol |
| Rollback copy | 回滚副本 | The stopped source copy kept for N days after a migration, never running at the same time as the live copy |
| Salamander | — | Hysteria 2 packet obfuscation; a client without the matching obfs password times out silently |

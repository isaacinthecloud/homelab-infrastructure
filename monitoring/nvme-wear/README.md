# NVMe wear check (Proxmox host)

smartd only emails when the drive sets a critical-warning bit, which comes far too late for wear: the previous boot drive (Crucial P3 Plus 500GB) reached **255% Percentage Used** before anyone noticed. This daily check tracks the trend instead.

`nvme-wear-check` runs at 09:00 from a systemd timer, appends a row to `/var/lib/nvme-wear/history.csv` and emails root (→ `proxmox-mail-forward` → SES) when:

| Trigger | Threshold |
|---|---|
| Critical-warning bits, spare drop, new media errors or error-log entries | any |
| Write volume since last run | > 100 GB/day (normal ≈ 30 GB/day, Dec 2026) |
| 30-day write rate vs rated endurance (600 TBW) | runs out in < 5 years |
| Percentage Used | any increase (one step ≈ 6 TB written) |
| Minutes above critical temperature (85 °C) | any increase |
| Monthly summary | 1st of the month, so silence means it's working |

Each mail lists the VM/CT volumes that wrote the most since the previous run (device-mapper write counters), so a runaway guest is named in the alert.

smartd also gets `-W 0,0,82` (email at the drive's own 82 °C warning threshold) and weekly short / monthly long self-tests.

## Install

```sh
install -m 755 nvme-wear-check /usr/local/sbin/
install -m 644 nvme-wear-check.service nvme-wear-check.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now nvme-wear-check.timer
nvme-wear-check --dry-run      # print without mailing or saving
nvme-wear-check --test-mail    # verify the mail path
```

Change `RATED_TBW` in the script when the drive is replaced, and move `/var/lib/nvme-wear/history.csv` aside.

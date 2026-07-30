"""Once-a-day digest of the crypto Pavlov variant test. READ-ONLY.
Appends a dated per-variant summary (all-time + last 24h) to crypto-pavlov-daily.md and
sends a Telegram digest. Schedule via a daily systemd timer."""
import json, datetime as dt
from pathlib import Path

from crypto_pavlov_paper import VARIANTS, ASSETS, LEDGER, variant_stats
try:
    from paths import REPORTS
except Exception:
    REPORTS = Path(r"C:\Reports\PurpleSalmon")
import notify

DAILY = REPORTS / "crypto-pavlov-daily.md"


def main():
    rows = [json.loads(l) for l in LEDGER.read_text(encoding="utf-8").splitlines() if l.strip()] \
        if LEDGER.exists() else []
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = (now - dt.timedelta(hours=24)).isoformat()
    rows24 = [r for r in rows if r.get("entry_ts", "") >= cutoff]

    MIN_N = 3   # don't crown a 1-2 trade fluke as "best"
    SYM = {"BTC": "₿", "ETH": "Ξ"}
    md = [f"## {now:%Y-%m-%d %H:%M} UTC"]
    tele = [f"\U0001F4CA  CRYPTO PAVLOV · {now:%m/%d %H:%M}", ""]
    for A in ASSETS:
        sym = SYM.get(A["name"], "")
        traded = [(v, variant_stats(rows, v["name"], A["name"])) for v in VARIANTS]
        traded = sorted([(v, s) for v, s in traded if s.get("settled")], key=lambda x: -x[1]["ev"])
        md.append(f"\n**{sym} {A['name']}**")
        tele.append(f"{sym} {A['name']}")
        if not traded:
            md.append("- no trades yet")
            tele += ["   no trades yet", ""]
            continue
        elig = [t for t in traded if t[1]["settled"] >= MIN_N]
        if elig:
            bv, bs = elig[0]
            tag = "" if bs["ev"] > 0 else "  ⚠️ best-of-bad"
            md.append(f"- \U0001F3C6 **{bv['name']}**  net {bs['ev']:+.1f}¢  ·  N={bs['settled']}{tag}")
            tele.append(f"\U0001F3C6 {bv['name']}  {bs['ev']:+.1f}¢  N{bs['settled']}{tag}")
        for v, s in traded:
            d = variant_stats(rows24, v["name"], A["name"])
            md.append(f"- `{v['name']:<11}` net {s['ev']:+.1f}¢ · gross {s['gross']:+.1f}¢ · "
                      f"win {s['win']:.0f}% · N={s['settled']}"
                      + (f" · 24h {d['ev']:+.1f}¢/N{d['settled']}" if d.get("settled") else ""))
            tele.append(f"   {v['name']:<11} {s['ev']:+5.1f}¢  N{s['settled']}")
        tele.append("")
    total = sum(1 for r in rows if r.get("settled") and r.get("exit_type") != "missed")
    foot = f"{total} trades total" + ("  ·  still noise (<20)" if total < 20 else "")
    md.append(f"\n_{foot}_")
    tele.append(foot)

    prev = DAILY.read_text(encoding="utf-8") if DAILY.exists() else "# Crypto Pavlov — Daily Digests\n"
    DAILY.write_text(prev.rstrip() + "\n\n" + "\n".join(md) + "\n", encoding="utf-8")
    sent = notify.send("\n".join(tele))
    print(f"[crypto-digest] wrote {DAILY}; telegram {'sent' if sent else 'unconfigured'}")


if __name__ == "__main__":
    main()

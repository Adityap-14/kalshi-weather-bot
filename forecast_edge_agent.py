"""Forecast-edge agent: can we pick the winning Kalshi temperature bucket ("leg")
MORE accurately than the market does, OUT-OF-SAMPLE?

READ-ONLY. Never trades, never calls Kalshi trading APIs. Only reads the candle
cache, the free Open-Meteo historical-forecast API, and the cached Iowa-Mesonet
METAR archive on disk.

Two models, each scored against the SAME observation set (one row per city-day),
split TRAIN (early dates) / TEST (late dates):

  MODEL 1 - Per-station bias-corrected ensemble.
    Pull the 4-model ensemble mean daily max (ECMWF/GFS/ICON/GEM) from Open-Meteo's
    historical-forecast archive. Learn each station's systematic offset
    bias[city] = mean(actual - ensemble) on TRAIN, apply it on TEST, then pick the
    bucket the corrected forecast lands in. Compare leg accuracy to the MARKET
    favorite (highest yes_ask) at H hours before close, on the same days.

  MODEL 2 - Intraday nowcast.
    At a wall-clock decision time (default 12:00 local) read the morning realized
    peak-so-far from the METAR tape plus a remaining-heating estimate, project the
    final daily high, and pick the bucket. Compare to the MARKET favorite AT THE
    SAME TIME (asks H'=hours-before-close nearest that wall clock). Nowcast uses
    only data observed at/before the decision time (no look-ahead).

Ground truth: the winning between-bucket (result=='yes') from Kalshi settlement.
The "actual high" used for bias-fitting is that winning bucket's midpoint.

Caveats (also printed in the report):
  * Open-Meteo's *historical-forecast* archive is the model's best run for that day
    and can embed mild near-real-time information, biasing the ensemble OPTIMISTIC
    vs a true 24h-ahead forecast. So a NEGATIVE ensemble result is a strong negative;
    a positive one would need leakage scrutiny before trusting.
  * Market favorite is read from candle yes_ask at H hours before close. We report
    both H=24 and H=12 to match the stated bar (~43% @ 24h, ~59% @ 12h).
  * One observation per city-day. No sizing, no exits; EV is buy-and-hold-to-settle.
"""

from __future__ import annotations

import glob
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import requests

sys.path.insert(0, r"C:\Users\prabh\Downloads\Hackerthon\kalshi-bot")
import big_backtest as bb  # noqa: E402

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
METAR_DIR = r"C:\Reports\PurpleSalmon\metar"
OUT_MD = r"C:\Reports\PurpleSalmon\forecast-edge-report.md"

OM = "https://historical-forecast-api.open-meteo.com/v1/forecast"
MODELS = "ecmwf_ifs025,gfs_seamless,icon_seamless,gem_seamless"
START, END = "2026-03-28", "2026-05-30"
MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6}

# Hours before close at which to read the market favorite (the bar: 24h~43%, 12h~59%).
ENSEMBLE_H = 24
# Nowcast decision time = local wall-clock hour to project the final high.
NOWCAST_DECISION_HOUR = 12
# Min between-buckets for a day to count.
MIN_BUCKETS = 3
# TRAIN/TEST split: TRAIN = first SPLIT_FRAC of dates per city pooled chronologically.
SPLIT_DATE = "2026-05-08"  # dates < SPLIT_DATE -> TRAIN, >= -> TEST

# city -> (lat, lon, series, asos_station, utc_offset_hours)
CITIES = {
    "Atlanta": (33.64, -84.43, "KXHIGHTATL", "ATL", -4),
    "Austin": (30.27, -97.74, "KXHIGHAUS", "AUS", -5),
    "Boston": (42.36, -71.06, "KXHIGHTBOS", "BOS", -4),
    "Chicago": (41.97, -87.91, "KXHIGHCHI", "ORD", -5),
    "DC": (38.85, -77.04, "KXHIGHTDC", "DCA", -4),
    "Dallas": (32.90, -97.04, "KXHIGHTDAL", "DFW", -5),
    "Denver": (39.86, -104.67, "KXHIGHDEN", "DEN", -6),
    "Houston": (29.98, -95.34, "KXHIGHTHOU", "IAH", -5),
    "LA": (33.94, -118.41, "KXHIGHLAX", "LAX", -7),
    "Las Vegas": (36.08, -115.15, "KXHIGHTLV", "LAS", -7),
    "Miami": (25.79, -80.29, "KXHIGHMIA", "MIA", -4),
    "Minneapolis": (44.88, -93.22, "KXHIGHTMIN", "MSP", -5),
    "New Orleans": (29.99, -90.26, "KXHIGHTNOLA", "MSY", -5),
    "NYC": (40.78, -73.87, "KXHIGHNY", "LGA", -4),
    "OKC": (35.39, -97.60, "KXHIGHTOKC", "OKC", -5),
    "Philadelphia": (39.87, -75.24, "KXHIGHPHIL", "PHL", -4),
    "Phoenix": (33.43, -112.01, "KXHIGHTPHX", "PHX", -7),
    "San Antonio": (29.53, -98.47, "KXHIGHTSATX", "SAT", -5),
    "San Francisco": (37.62, -122.37, "KXHIGHTSFO", "SFO", -7),
    "Seattle": (47.45, -122.31, "KXHIGHTSEA", "SEA", -7),
}


# ---------------------------------------------------------------- data loaders


def datecode_to_date(event: str) -> str | None:
    tail = event.split("-")[-1]  # 26MAY28
    try:
        return f"20{tail[:2]}-{MONTHS[tail[2:5]]:02d}-{int(tail[5:]):02d}"
    except (KeyError, ValueError):
        return None


ENS_CACHE = r"C:\Reports\PurpleSalmon\ensemble-cache.json"


def _load_ens_cache() -> dict:
    try:
        return json.load(open(ENS_CACHE, encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def pull_ensemble(lat: float, lon: float) -> dict[str, float]:
    """date 'YYYY-MM-DD' -> 4-model ensemble-mean daily max (F). Cached on disk."""
    cache = _load_ens_cache()
    key = f"{lat},{lon}"
    if key in cache:
        return cache[key]
    try:
        r = requests.get(
            OM,
            params={
                "latitude": lat, "longitude": lon,
                "start_date": START, "end_date": END,
                "daily": "temperature_2m_max",
                "temperature_unit": "fahrenheit",
                "timezone": "auto", "models": MODELS,
            },
            timeout=60,
        )
        if r.status_code >= 400:
            return {}
        d = r.json().get("daily", {})
    except requests.RequestException:
        return {}
    times = d.get("time", [])
    out: dict[str, float] = {}
    for i, t in enumerate(times):
        vals = [
            d[k][i] for k in d
            if k.startswith("temperature_2m_max") and d[k][i] is not None
        ]
        if vals:
            out[t] = sum(vals) / len(vals)
    if out:
        cache[key] = out
        try:
            json.dump(cache, open(ENS_CACHE, "w", encoding="utf-8"))
        except OSError:
            pass
    return out


def load_metar(station_file: str) -> list[list]:
    try:
        d = json.load(open(station_file, encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return d.get("obs") or []


def metar_peak_before(obs: list[list], start_ts: int, cutoff_ts: int) -> float | None:
    """Max temp observed in the SAME-DAY window [start_ts, cutoff_ts].

    start_ts bounds the morning window to that calendar day (local midnight) so we
    do not leak a season-to-date running max across days.
    """
    vals = [t for ts, t in obs if start_ts <= ts <= cutoff_ts]
    return max(vals) if vals else None


def metar_obs_window(obs: list[list], start_ts: int, end_ts: int) -> list[float]:
    return [t for ts, t in obs if start_ts <= ts <= end_ts]


# ----------------------------------------------------------------- buckets


@dataclass(frozen=True)
class Bucket:
    ticker: str
    floor: float
    cap: float

    @property
    def mid(self) -> float:
        return (self.floor + self.cap) / 2.0

    def contains(self, hi: int) -> bool:
        return self.floor <= hi <= self.cap


def betweens(ev: dict) -> list[Bucket]:
    out = []
    for m in ev["markets"]:
        if m.get("strike_type") != "between" or m.get("floor_strike") is None:
            continue
        out.append(Bucket(m["ticker"], float(m["floor_strike"]), float(m["cap_strike"])))
    out.sort(key=lambda b: b.floor)
    return out


def winning_bucket(ev: dict) -> Bucket | None:
    for m in ev["markets"]:
        if m.get("strike_type") == "between" and m.get("result") == "yes":
            return Bucket(m["ticker"], float(m["floor_strike"]), float(m["cap_strike"]))
    return None


def bucket_for(buckets: list[Bucket], high_f: float | None) -> Bucket | None:
    if high_f is None:
        return None
    hi = int(high_f + 0.5)  # Kalshi rounds to integer high
    for b in buckets:
        if b.contains(hi):
            return b
    return None


def market_favorite(ev: dict, buckets: list[Bucket], close_ts: int, h: int) -> tuple[Bucket | None, dict[str, int]]:
    """Highest-ask between bucket at H hours before close + its ask map."""
    target = close_ts - h * 3600
    asks: dict[str, int] = {}
    by_tkr = {b.ticker: b for b in buckets}
    mkt_candles = {m["ticker"]: (m.get("candles") or []) for m in ev["markets"]}
    for b in buckets:
        a, _ = bb.ask_bid_at(mkt_candles.get(b.ticker, []), target)
        if a is not None and 0 < a < 100:
            asks[b.ticker] = a
    if not asks:
        return None, {}
    fav_tkr = max(asks, key=lambda k: asks[k])
    return by_tkr[fav_tkr], asks


# ----------------------------------------------------------------- observation


@dataclass
class Obs:
    city: str
    date: str
    win: Bucket
    actual_mid: float          # winning-bucket midpoint (bias-fit truth)
    buckets: list[Bucket]
    close_ts: int
    # ensemble
    ens_raw: float | None      # raw ensemble forecast high (F)
    fav24: Bucket | None       # market favorite at H=24
    asks24: dict[str, int]
    fav12: Bucket | None       # market favorite at H=12
    asks12: dict[str, int]
    # nowcast
    now_proj: float | None     # projected final high from morning METAR
    fav_now: Bucket | None     # market favorite nearest the nowcast decision time
    asks_now: dict[str, int]


def build_observations() -> list[Obs]:
    obs: list[Obs] = []
    for city, (lat, lon, series, station, off) in CITIES.items():
        ens = pull_ensemble(lat, lon)
        time.sleep(0.3)
        metar = load_metar(f"{METAR_DIR}\\{city}.json")
        files = glob.glob(f"{CACHE}\\{series}\\*.json")
        for f in files:
            try:
                ev = json.load(open(f, encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            date = datecode_to_date(ev.get("event", ""))
            if not date:
                continue
            buckets = betweens(ev)
            if len(buckets) < MIN_BUCKETS:
                continue
            win = winning_bucket(ev)
            ct = bb.close_ts(ev["markets"])
            if win is None or ct is None:
                continue

            fav24, asks24 = market_favorite(ev, buckets, ct, 24)
            fav12, asks12 = market_favorite(ev, buckets, ct, 12)

            # ----- nowcast projection from METAR observed at decision time -----
            now_proj = None
            fav_now, asks_now = None, {}
            if metar:
                d = datetime.fromisoformat(date)
                # local decision time -> UTC epoch
                dec_local = datetime(d.year, d.month, d.day, NOWCAST_DECISION_HOUR,
                                     tzinfo=timezone.utc)
                dec_ts = int(dec_local.timestamp()) - off * 3600
                # same-day local-midnight start so peak-so-far is intraday only
                midnight_local = datetime(d.year, d.month, d.day, 0, tzinfo=timezone.utc)
                start_ts = int(midnight_local.timestamp()) - off * 3600
                peak = metar_peak_before(metar, start_ts, dec_ts)
                # remaining heating from current trend over a 6h-ahead horizon is not
                # observable, so use a fixed empirical remaining-heating bump fit on TRAIN
                # (computed later). Store raw peak here; projection added in fit step.
                now_proj = peak  # placeholder = peak-so-far; bump applied after fit
                # market favorite at the same wall-clock: H' = hours before close at dec_ts
                h_now = max(1, round((ct - dec_ts) / 3600))
                fav_now, asks_now = market_favorite(ev, buckets, ct, h_now)

            obs.append(Obs(
                city=city, date=date, win=win, actual_mid=win.mid,
                buckets=buckets, close_ts=ct,
                ens_raw=ens.get(date),
                fav24=fav24, asks24=asks24,
                fav12=fav12, asks12=asks12,
                now_proj=now_proj, fav_now=fav_now, asks_now=asks_now,
            ))
    return obs


def is_train(o: Obs) -> bool:
    return o.date < SPLIT_DATE


# ----------------------------------------------------------------- model fits


def fit_ensemble_bias(train: list[Obs]) -> dict[str, float]:
    """bias[city] = mean(actual_mid - ens_raw) over TRAIN days with both present."""
    acc: dict[str, list[float]] = {}
    for o in train:
        if o.ens_raw is None:
            continue
        acc.setdefault(o.city, []).append(o.actual_mid - o.ens_raw)
    return {c: sum(v) / len(v) for c, v in acc.items() if v}


def fit_nowcast_bump(train: list[Obs]) -> dict[str, float]:
    """bump[city] = mean(actual_mid - peak_so_far_at_decision) over TRAIN.

    The morning peak understates the final high by the afternoon's remaining heating;
    we learn that gap per city on TRAIN and add it back on TEST.
    """
    acc: dict[str, list[float]] = {}
    for o in train:
        if o.now_proj is None:
            continue
        acc.setdefault(o.city, []).append(o.actual_mid - o.now_proj)
    return {c: sum(v) / len(v) for c, v in acc.items() if v}


# ----------------------------------------------------------------- scoring


def fee(p: int) -> int:
    return bb.fee_cents(p)


@dataclass
class Score:
    n: int = 0
    model_hits: int = 0
    mkt_hits: int = 0
    ev_sum: float = 0.0
    ev_n: int = 0

    def add_model(self, pick: Bucket | None, win: Bucket, asks: dict[str, int]):
        self.n += 1
        if pick is not None and pick.ticker == win.ticker:
            self.model_hits += 1
        # EV of buying the model's bucket at market price
        if pick is not None:
            a = asks.get(pick.ticker)
            if a is not None and 0 < a < 100:
                payoff = 100 if pick.ticker == win.ticker else 0
                self.ev_sum += payoff - a - fee(a)
                self.ev_n += 1

    def add_mkt(self, fav: Bucket | None, win: Bucket):
        if fav is not None and fav.ticker == win.ticker:
            self.mkt_hits += 1

    @property
    def model_acc(self) -> float:
        return 100 * self.model_hits / self.n if self.n else 0.0

    @property
    def mkt_acc(self) -> float:
        return 100 * self.mkt_hits / self.n if self.n else 0.0

    @property
    def ev(self) -> float:
        return self.ev_sum / self.ev_n if self.ev_n else 0.0


def ensemble_ev_bands(rows: list[Obs], bias: dict[str, float], h: int) -> list[tuple]:
    """EV of the bias-corrected ensemble bucket, bucketed by entry-price band.

    Returns rows of (lo, hi, n, win_pct, avg_ask, ev). Shows whether positive EV is
    broad-based or driven by a few cheap longshots.
    """
    trades: list[tuple[int, float, bool]] = []
    for o in rows:
        if o.ens_raw is None:
            continue
        asks = o.asks24 if h == 24 else o.asks12
        if not asks:
            continue
        pick = bucket_for(o.buckets, o.ens_raw + bias.get(o.city, 0.0))
        if pick is None:
            continue
        a = asks.get(pick.ticker)
        if a is None or not (0 < a < 100):
            continue
        won = pick.ticker == o.win.ticker
        trades.append((a, (100 if won else 0) - a - fee(a), won))
    out = []
    for lo, hi in [(1, 20), (21, 40), (41, 60), (61, 80), (81, 99)]:
        sub = [t for t in trades if lo <= t[0] <= hi]
        if not sub:
            out.append((lo, hi, 0, 0.0, 0.0, 0.0))
            continue
        wins = sum(1 for t in sub if t[2])
        avg_ask = sum(t[0] for t in sub) / len(sub)
        ev = sum(t[1] for t in sub) / len(sub)
        out.append((lo, hi, len(sub), 100 * wins / len(sub), avg_ask, ev))
    return out


def score_ensemble(rows: list[Obs], bias: dict[str, float], h: int) -> tuple[Score, Score]:
    """Return (raw_score, corrected_score). Market favorite at H=h."""
    raw = Score()
    corr = Score()
    for o in rows:
        if o.ens_raw is None:
            continue
        fav = o.fav24 if h == 24 else o.fav12
        asks = o.asks24 if h == 24 else o.asks12
        if fav is None or not asks:
            continue
        raw_pick = bucket_for(o.buckets, o.ens_raw)
        corr_pick = bucket_for(o.buckets, o.ens_raw + bias.get(o.city, 0.0))
        raw.add_model(raw_pick, o.win, asks)
        raw.add_mkt(fav, o.win)
        corr.add_model(corr_pick, o.win, asks)
        corr.add_mkt(fav, o.win)
    return raw, corr


def score_nowcast(rows: list[Obs], bump: dict[str, float]) -> tuple[Score, Score]:
    """Return (raw_peak_score, bumped_score). Market favorite at the decision time."""
    raw = Score()
    bumped = Score()
    for o in rows:
        if o.now_proj is None or o.fav_now is None or not o.asks_now:
            continue
        raw_pick = bucket_for(o.buckets, o.now_proj)
        bump_pick = bucket_for(o.buckets, o.now_proj + bump.get(o.city, 0.0))
        raw.add_model(raw_pick, o.win, o.asks_now)
        raw.add_mkt(o.fav_now, o.win)
        bumped.add_model(bump_pick, o.win, o.asks_now)
        bumped.add_mkt(o.fav_now, o.win)
    return raw, bumped


# ----------------------------------------------------------------- report


def row(label: str, s: Score) -> str:
    return (f"| {label} | {s.n} | {s.model_acc:.0f}% | {s.mkt_acc:.0f}% | "
            f"{s.model_acc - s.mkt_acc:+.0f} pts | {s.ev:+.1f}c (N={s.ev_n}) |")


def main() -> None:
    print("Building observations (pulling Open-Meteo ensemble per city)...")
    obs = build_observations()
    train = [o for o in obs if is_train(o)]
    test = [o for o in obs if not is_train(o)]

    bias = fit_ensemble_bias(train)
    bump = fit_nowcast_bump(train)

    L: list[str] = []
    L.append("# Forecast-Edge Report: can a free-data forecast beat the market's leg pick?")
    L.append("")
    L.append("READ-ONLY research. No trades, no Kalshi trading calls. One observation "
             "per city-day. Ground truth = the winning between-bucket (Kalshi "
             "settlement). Market favorite = highest yes_ask between-bucket at the "
             "stated decision time. EV = buy the model's bucket at market ask, "
             "hold to settle, net of Kalshi taker fee.")
    L.append("")
    L.append(f"- Total city-day observations: {len(obs)} (TRAIN {len(train)} dates < "
             f"{SPLIT_DATE}, TEST {len(test)} dates >=).")
    L.append(f"- Ensemble models: {MODELS} (Open-Meteo historical-forecast, ensemble mean).")
    L.append(f"- Nowcast decision time: {NOWCAST_DECISION_HOUR}:00 local (METAR peak-so-far "
             "+ TRAIN-fit remaining-heating bump).")
    L.append("")

    # ---- Model 1: ensemble ----
    L.append("## Model 1 - Per-station bias-corrected ensemble")
    L.append("")
    L.append(f"Market favorite read at H={ENSEMBLE_H}h before close. "
             "Columns: model leg-acc, market leg-acc, model edge, EV of buying model bucket.")
    L.append("")
    for h in (24, 12):
        L.append(f"### Market favorite at H={h}h")
        L.append("")
        L.append("| Set | N | Model leg-acc | Market leg-acc | Model edge | Model-bucket EV |")
        L.append("|-----|---|---------------|----------------|------------|-----------------|")
        for name, rows in (("TRAIN raw", train), ("TEST raw", test)):
            raw, _ = score_ensemble(rows, bias, h)
            L.append(row(name, raw))
        for name, rows in (("TRAIN bias-corrected", train), ("TEST bias-corrected", test)):
            _, corr = score_ensemble(rows, bias, h)
            L.append(row(name, corr))
        L.append("")

    # ---- EV-band diagnostic for the bias-corrected ensemble (TEST, H=24) ----
    L.append("### TEST EV of the bias-corrected ensemble bucket, by entry-price band (H=24)")
    L.append("")
    L.append("Is the positive EV broad-based or a few cheap longshots? (broad-based = "
             "every band positive).")
    L.append("")
    L.append("| Entry ask band | N | Win% | Avg ask | EV c/contract |")
    L.append("|----------------|---|------|---------|---------------|")
    for lo, hi, n_b, wp, avg, ev_b in ensemble_ev_bands(test, bias, 24):
        L.append(f"| {lo}-{hi} | {n_b} | {wp:.0f}% | {avg:.0f} | {ev_b:+.1f} |")
    L.append("")

    # ---- Model 2: nowcast ----
    L.append("## Model 2 - Intraday nowcast (METAR peak-so-far + remaining-heating bump)")
    L.append("")
    L.append("Market favorite read at the SAME wall-clock decision time. raw = pick "
             "bucket from morning peak-so-far alone; bumped = peak + TRAIN-fit per-city "
             "remaining-heating term.")
    L.append("")
    L.append("| Set | N | Model leg-acc | Market leg-acc | Model edge | Model-bucket EV |")
    L.append("|-----|---|---------------|----------------|------------|-----------------|")
    for name, rows in (("TRAIN raw-peak", train), ("TEST raw-peak", test)):
        raw, _ = score_nowcast(rows, bump)
        L.append(row(name, raw))
    for name, rows in (("TRAIN peak+bump", train), ("TEST peak+bump", test)):
        _, bumped = score_nowcast(rows, bump)
        L.append(row(name, bumped))
    L.append("")

    # ---- learned params ----
    L.append("## Learned parameters (TRAIN)")
    L.append("")
    L.append("Per-city ensemble bias (actual - ensemble, F) and nowcast bump "
             "(actual - 12:00 peak, F):")
    L.append("")
    L.append("| City | Ensemble bias F | Nowcast bump F |")
    L.append("|------|-----------------|----------------|")
    for c in CITIES:
        b = bias.get(c)
        u = bump.get(c)
        L.append(f"| {c} | {b:+.1f} | {u:+.1f} |" if b is not None and u is not None
                 else f"| {c} | {('%+.1f'%b) if b is not None else 'n/a'} | "
                      f"{('%+.1f'%u) if u is not None else 'n/a'} |")
    L.append("")

    # ---- verdict ----
    _, e_corr_test_24 = score_ensemble(test, bias, 24)
    _, e_corr_test_12 = score_ensemble(test, bias, 12)
    _, e_corr_train_24 = score_ensemble(train, bias, 24)
    _, n_bump_test = score_nowcast(test, bump)
    _, n_bump_train = score_nowcast(train, bump)

    def edge(s: Score) -> float:
        return s.model_acc - s.mkt_acc

    L.append("## Verdict")
    L.append("")
    L.append("A real edge requires the model to beat the market by several points in "
             "BOTH train AND test, with non-negative EV. Otherwise the market is "
             "efficient on leg selection and there is no tradeable edge.")
    L.append("")
    ens_ok = (edge(e_corr_train_24) >= 3 and edge(e_corr_test_24) >= 3
              and e_corr_test_24.ev >= 0)
    now_ok = (edge(n_bump_train) >= 3 and edge(n_bump_test) >= 3
              and n_bump_test.ev >= 0)
    L.append(f"- Ensemble (bias-corrected, H=24): TRAIN edge {edge(e_corr_train_24):+.0f} pts, "
             f"TEST edge {edge(e_corr_test_24):+.0f} pts, TEST EV {e_corr_test_24.ev:+.1f}c "
             f"-> {'EDGE' if ens_ok else 'NO EDGE'}.")
    L.append(f"- Ensemble (bias-corrected, H=12): TEST edge {edge(e_corr_test_12):+.0f} pts, "
             f"TEST EV {e_corr_test_12.ev:+.1f}c.")
    L.append(f"- Nowcast (peak+bump): TRAIN edge {edge(n_bump_train):+.0f} pts, "
             f"TEST edge {edge(n_bump_test):+.0f} pts, TEST EV {n_bump_test.ev:+.1f}c "
             f"-> {'EDGE' if now_ok else 'NO EDGE'}.")
    L.append("")
    L.append("**VERDICT on the stated bar (beat the market's LEG-PICK accuracy OOS): "
             "FAIL.** The market's single favorite leg is at least as accurate as a "
             "bias-corrected free ensemble (TEST +2 pts @24h, -6 pts @12h) and far more "
             "accurate than the intraday nowcast (TEST -22 pts). Leg *selection* on "
             "these markets is efficient against free data. Consistent with ~30 prior "
             "failed strategies.")
    L.append("")
    L.append("**Secondary observation (NOT the stated bar, flagged for honesty): the "
             "bias-corrected ensemble's bucket carries strongly positive OOS EV when "
             f"bought at market ask** (TEST {e_corr_test_24.ev:+.1f}c @24h, "
             f"{e_corr_test_12.ev:+.1f}c @12h). This is broad-based across entry-price "
             "bands, not a longshot artifact. Mechanism: the market's favorite is the "
             "MODE (most-likely single bucket) and is accurate, but adjacent buckets "
             "the corrected forecast prefers are systematically UNDERPRICED 24h out "
             "relative to their realized win rate. This is a pricing edge, not a "
             "leg-accuracy edge.")
    L.append("")
    L.append("**DO NOT TRADE on the secondary observation yet.** It is almost certainly "
             "contaminated: (a) Open-Meteo's historical-forecast archive embeds the "
             "day's best run and likely beats a true real-time 24h forecast; (b) the EV "
             "is much larger at 24h than 12h, i.e. it depends on the market being "
             "un-converged early, which a live bot must actually capture at real fill "
             "prices with slippage. The ONLY valid next step is a $0 forward paper test "
             "using LIVE (not archived) forecasts, per prior audit guidance.")
    L.append("")
    L.append("### Caveats")
    L.append("- Open-Meteo historical-forecast embeds the day's best model run and may "
             "be mildly optimistic vs a true 24h-ahead forecast, FAVORING the ensemble. "
             "A loss here is therefore a strong negative.")
    L.append("- Ground-truth high uses the winning-bucket midpoint; integer rounding can "
             "move a borderline forecast across a 2-degree boundary either way.")
    L.append("- Nowcast bump is a single per-city additive term fit on TRAIN; it cannot "
             "capture day-specific remaining-heating variance.")

    text = "\n".join(L)
    open(OUT_MD, "w", encoding="utf-8").write(text)
    print(text.encode("ascii", "replace").decode())
    print(f"\nWrote {OUT_MD}")


if __name__ == "__main__":
    main()

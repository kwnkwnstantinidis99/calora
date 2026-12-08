"""Market prices from Energinet's Energi Data Service (EDS).

Public, free, no API key: https://www.energidataservice.dk/  (Energinet, the
Danish TSO). The server fetches and caches; the browser never calls EDS
directly (the page's Content-Security-Policy only allows its own origin).

Datasets used
  Elspotprices            hourly day-ahead price per bidding zone, DKK/MWh,
                          history up to 30 Sep 2025 (then replaced by ...)
  DayAheadPrices          15-minute day-ahead price per bidding zone, DKK/MWh,
                          from 1 Oct 2025 -- averaged here to hours
  GasDailyBalancingPrice  daily neutral gas price, DKK/kWh (upper heating value)
  DatahubPricelist        grid tariffs of every grid company (DKK/kWh, 24 hourly
                          prices per row, valid from/to in Danish local time)

Everything is kept as plain JSON next to the database, so the website keeps
working (on the last data) when EDS or the internet is unreachable, e.g. in a
demo. Prices here are market prices: the customer-bill build-up (tariffs,
taxes) lives in ``bill.py``.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_right
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # Danish local time for time-of-use tariffs
    from zoneinfo import ZoneInfo
    DK_TZ = ZoneInfo("Europe/Copenhagen")
except Exception:  # pragma: no cover -- no tz database: fall back to CET without summer time
    DK_TZ = timezone(timedelta(hours=1))

EDS_BASE = "https://api.energidataservice.dk/dataset/"
AREAS = ("DK1", "DK2")
AREA_NAMES = {"DK1": "DK1 — West Denmark (Jutland, Funen)", "DK2": "DK2 — East Denmark (Zealand, Copenhagen)"}
ELSPOT_LAST_HOUR = datetime(2025, 10, 1, tzinfo=timezone.utc)  # DayAheadPrices takes over from here
HISTORY_YEARS = 5
PAGE = 100_000
MAX_PAGES = 20
GLN_RE = re.compile(r"^\d{13}$")
CODE_RE = re.compile(r"^[A-Za-z0-9_\-.]{1,40}$")
EUR_DKK_FALLBACK = 7.46

SOURCES = {
    "electricity": "Energinet, Energi Data Service: Elspotprices (hourly, to 30 Sep 2025) and DayAheadPrices "
                   "(15-minute, from 1 Oct 2025, averaged to hours). Day-ahead market price, DKK/MWh.",
    "gas": "Energinet, Energi Data Service: GasDailyBalancingPrice, neutral gas price (DKK/kWh, upper heating "
           "value), daily.",
    "tariffs": "Energinet, Energi Data Service: DatahubPricelist (tariffs of each grid company, D03 = tariff).",
}

Fetcher = Callable[[str, Dict[str, str]], Dict[str, Any]]


class MarketDataError(RuntimeError):
    pass


class RateLimited(MarketDataError):
    """EDS answered 429; ``wait`` is how many seconds it asked for."""
    def __init__(self, msg: str, wait: float):
        super().__init__(msg)
        self.wait = wait


def _retry_after(body: str, header: Optional[str]) -> float:
    m = re.search(r"in (\d+) seconds", body or "")
    if m:
        return float(m.group(1))
    try:
        return float(header) if header else 30.0
    except ValueError:
        return 30.0


def _ssl_context():
    """Use certifi's certificates when available: some Python installs on macOS
    ship without a CA bundle and every HTTPS call fails otherwise."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # pragma: no cover
        return ssl.create_default_context()


def _http_get_json(dataset: str, params: Dict[str, str]) -> Dict[str, Any]:
    url = EDS_BASE + dataset + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "heatpump-feasibility/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90, context=_ssl_context()) as r:  # noqa: S310 -- fixed https host
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            body = ""
        if e.code == 429:
            raise RateLimited(f"Energi Data Service rate limit for {dataset}: {body}",
                              _retry_after(body, e.headers.get("Retry-After") if e.headers else None)) from e
        raise MarketDataError(f"Energi Data Service answered {e.code} for {dataset}: {body}") from e
    except Exception as e:  # network, SSL or JSON error: one message for the user
        raise MarketDataError(f"Energi Data Service could not be reached for {dataset} ({type(e).__name__}: {e}).") from e


MAX_RETRIES = 6
MAX_WAIT_S = 120.0
PAUSE_S = 1.0          # between requests, to stay under EDS's rate limit
_notify: Callable[[str], None] = lambda msg: None  # set by MarketStore.refresh for progress messages
_sleep: Callable[[float], None] = time.sleep


def _get_with_retry(get: Fetcher, dataset: str, params: Dict[str, str]) -> Dict[str, Any]:
    for attempt in range(MAX_RETRIES + 1):
        try:
            return get(dataset, params)
        except RateLimited as e:
            if attempt == MAX_RETRIES:
                raise
            wait = min(max(e.wait, 1.0), MAX_WAIT_S) + 1.0
            _notify(f"Energinet asks us to slow down: waiting {wait:.0f} s…")
            _sleep(wait)
    raise MarketDataError("unreachable")  # pragma: no cover


def fetch_records(dataset: str, params: Dict[str, str], fetcher: Optional[Fetcher] = None) -> List[Dict[str, Any]]:
    """All records for a query, page by page, waiting out EDS's rate limit."""
    get = fetcher or _http_get_json
    out: List[Dict[str, Any]] = []
    for page in range(MAX_PAGES):
        if fetcher is None and page:
            _sleep(PAUSE_S)
        body = _get_with_retry(get, dataset, {**params, "limit": str(PAGE), "offset": str(page * PAGE)})
        recs = body.get("records") or []
        out.extend(recs)
        if len(recs) < PAGE:
            return out
    raise MarketDataError(f"{dataset}: more than {PAGE * MAX_PAGES:,} records; narrow the period.")


# ---------------------------------------------------------------------------
# Small time helpers (all series are kept in UTC, hour or day steps)
# ---------------------------------------------------------------------------
def _parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(str(s)[:19]).replace(tzinfo=timezone.utc)


def _iso_hour(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00")


def _hour_floor(t: datetime) -> datetime:
    return t.replace(minute=0, second=0, microsecond=0)


def _num(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
def fetch_electricity_hourly(area: str, start: datetime, end: datetime,
                             fetcher: Optional[Fetcher] = None) -> Dict[datetime, float]:
    """Hourly day-ahead price (DKK/MWh) for one bidding zone, UTC hours."""
    if area not in AREAS:
        raise ValueError("area must be DK1 or DK2")
    flt = json.dumps({"PriceArea": [area]})
    hours: Dict[datetime, float] = {}
    if start < ELSPOT_LAST_HOUR:
        recs = fetch_records("Elspotprices", {
            "start": start.strftime("%Y-%m-%dT%H:%M"), "end": min(end, ELSPOT_LAST_HOUR).strftime("%Y-%m-%dT%H:%M"),
            "filter": flt, "columns": "HourUTC,SpotPriceDKK,SpotPriceEUR", "sort": "HourUTC asc", "timezone": "UTC"},
            fetcher)
        for r in recs:
            v = _num(r.get("SpotPriceDKK"))
            if v is None and _num(r.get("SpotPriceEUR")) is not None:
                v = _num(r.get("SpotPriceEUR")) * EUR_DKK_FALLBACK
            if v is not None and r.get("HourUTC"):
                hours[_hour_floor(_parse_utc(r["HourUTC"]))] = v
    if end > ELSPOT_LAST_HOUR:
        recs = fetch_records("DayAheadPrices", {
            "start": max(start, ELSPOT_LAST_HOUR).strftime("%Y-%m-%dT%H:%M"), "end": end.strftime("%Y-%m-%dT%H:%M"),
            "filter": flt, "columns": "TimeUTC,DayAheadPriceDKK", "sort": "TimeUTC asc", "timezone": "UTC"}, fetcher)
        acc: Dict[datetime, List[float]] = {}
        for r in recs:
            v = _num(r.get("DayAheadPriceDKK"))
            if v is not None and r.get("TimeUTC"):
                acc.setdefault(_hour_floor(_parse_utc(r["TimeUTC"])), []).append(v)
        for h, vs in acc.items():
            hours[h] = sum(vs) / len(vs)
    return hours


def fetch_gas_daily(start: date, end: date, fetcher: Optional[Fetcher] = None) -> Dict[date, float]:
    """Daily neutral gas price, DKK/MWh (EDS gives DKK/kWh)."""
    recs = fetch_records("GasDailyBalancingPrice", {
        "start": start.isoformat(), "end": end.isoformat(),
        "columns": "GasDay,NeutralGasPriceDKK_kWh", "sort": "GasDay asc"}, fetcher)
    out: Dict[date, float] = {}
    for r in recs:
        v = _num(r.get("NeutralGasPriceDKK_kWh"))
        if v is not None and r.get("GasDay"):
            out[date.fromisoformat(str(r["GasDay"])[:10])] = v * 1000.0
    return out


# ---------------------------------------------------------------------------
# Series <-> JSON
# ---------------------------------------------------------------------------
def _pack_hours(hours: Dict[datetime, float]) -> Dict[str, Any]:
    if not hours:
        return {"start": None, "values": []}
    t0, t1 = min(hours), max(hours)
    n = int((t1 - t0).total_seconds() // 3600) + 1
    vals = [None] * n
    for t, v in hours.items():
        vals[int((t - t0).total_seconds() // 3600)] = round(v, 3)
    return {"start": _iso_hour(t0), "values": vals}


def _unpack_hours(p: Dict[str, Any]) -> Dict[datetime, float]:
    if not p or not p.get("start"):
        return {}
    t0 = _parse_utc(p["start"])
    return {t0 + timedelta(hours=i): v for i, v in enumerate(p["values"]) if v is not None}


def _pack_days(days: Dict[date, float]) -> Dict[str, Any]:
    if not days:
        return {"start": None, "values": []}
    d0, d1 = min(days), max(days)
    vals = [None] * ((d1 - d0).days + 1)
    for d, v in days.items():
        vals[(d - d0).days] = round(v, 3)
    return {"start": d0.isoformat(), "values": vals}


def _unpack_days(p: Dict[str, Any]) -> Dict[date, float]:
    if not p or not p.get("start"):
        return {}
    d0 = date.fromisoformat(p["start"])
    return {d0 + timedelta(days=i): v for i, v in enumerate(p["values"]) if v is not None}


# ---------------------------------------------------------------------------
# Statistics (pure functions, tested)
# ---------------------------------------------------------------------------
def percentile(xs: Sequence[float], q: float) -> Optional[float]:
    s = sorted(x for x in xs if x is not None)
    if not s:
        return None
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * q
    f = math.floor(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def mean(xs: Iterable[Optional[float]]) -> Optional[float]:
    v = [x for x in xs if x is not None]
    return sum(v) / len(v) if v else None


def monthly_means(points: Dict[Any, float], key: Callable[[Any], str]) -> List[Tuple[str, float, int]]:
    """[(YYYY-MM, mean, count)] in month order."""
    acc: Dict[str, List[float]] = {}
    for t, v in points.items():
        acc.setdefault(key(t), []).append(v)
    return [(m, sum(vs) / len(vs), len(vs)) for m, vs in sorted(acc.items())]


def rolling_annual(monthly: List[Tuple[str, float, int]], min_share: float = 0.5) -> List[Tuple[str, float]]:
    """12-month rolling average (count-weighted), one value per month end.
    A window is skipped when a month is missing or has less than ``min_share``
    of the window's median number of data points."""
    out = []
    for i in range(11, len(monthly)):
        win = monthly[i - 11:i + 1]
        y0, m0 = map(int, win[0][0].split("-"))
        y1, m1 = map(int, win[-1][0].split("-"))
        if (y1 - y0) * 12 + (m1 - m0) != 11:
            continue  # a gap in the months
        counts = sorted(c for _, _, c in win)
        if counts[0] < min_share * counts[len(counts) // 2]:
            continue
        tot = sum(counts)
        out.append((win[-1][0], sum(v * c for _, v, c in win) / tot))
    return out


def correlation(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    n = len(a)
    if n < 3 or n != len(b):
        return None
    ma, mb = sum(a) / n, sum(b) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    if sa == 0 or sb == 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb)


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
class MarketStore:
    """Cached market data, one JSON file per bidding zone plus one for gas."""

    def __init__(self, folder: Path, fetcher: Optional[Fetcher] = None, now: Optional[Callable[[], datetime]] = None):
        self.folder = Path(folder)
        self.fetcher = fetcher
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._mem: Dict[str, Any] = {}

    # ---- files --------------------------------------------------------------
    def _file(self, name: str) -> Path:
        return self.folder / f"{name}.json"

    def _read(self, name: str) -> Optional[Dict[str, Any]]:
        if name in self._mem:
            return self._mem[name]
        p = self._file(name)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            return None
        self._mem[name] = data
        return data

    def _write(self, name: str, data: Dict[str, Any]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self._file(name).with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")))
        tmp.replace(self._file(name))
        self._mem[name] = data

    # ---- refresh ------------------------------------------------------------
    def refresh(self, areas: Sequence[str] = AREAS, years: int = HISTORY_YEARS,
                progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """Fetch what is missing (incremental after the first time)."""
        global _notify
        say = progress or (lambda msg: None)
        with self._lock:
            _notify = say
            now = self.now()
            end = _hour_floor(now) + timedelta(days=2)  # tomorrow's day-ahead prices when published
            first = datetime(now.year - years, now.month, 1, tzinfo=timezone.utc)
            done = {}
            for area in areas:
                old = self._read("elec_" + area) or {}
                hours = _unpack_hours(old.get("series") or {})
                start = first
                if hours:
                    start = max(first, max(hours) - timedelta(days=3))
                say(f"Electricity {area}, from {start:%Y-%m-%d}…")
                new = fetch_electricity_hourly(area, start, end, self.fetcher)
                hours.update(new)
                hours = {t: v for t, v in hours.items() if t >= first}
                self._write("elec_" + area, {"version": 1, "area": area, "fetched_at": now.isoformat(timespec="seconds"),
                                             "series": _pack_hours(hours), "source": SOURCES["electricity"]})
                done[area] = len(new)
            oldg = self._read("gas") or {}
            days = _unpack_days(oldg.get("series") or {})
            gstart = first.date()
            if days:
                gstart = max(gstart, max(days) - timedelta(days=7))
            say(f"Gas, from {gstart:%Y-%m-%d}…")
            newg = fetch_gas_daily(gstart, (now + timedelta(days=2)).date(), self.fetcher)
            days.update(newg)
            days = {d: v for d, v in days.items() if d >= first.date()}
            self._write("gas", {"version": 1, "fetched_at": now.isoformat(timespec="seconds"),
                                "series": _pack_days(days), "source": SOURCES["gas"]})
            done["gas"] = len(newg)
            _notify = lambda msg: None
            return done

    # ---- reads --------------------------------------------------------------
    def electricity(self, area: str) -> Dict[datetime, float]:
        d = self._read("elec_" + area)
        return _unpack_hours(d["series"]) if d else {}

    def gas(self) -> Dict[date, float]:
        d = self._read("gas")
        return _unpack_days(d["series"]) if d else {}

    def fetched_at(self, area: str) -> Optional[str]:
        d = self._read("elec_" + area)
        g = self._read("gas")
        return min([x["fetched_at"] for x in (d, g) if x] or [None]) if (d or g) else None

    def available(self, area: str) -> bool:
        return bool(self._read("elec_" + area)) and bool(self._read("gas"))

    # ---- what the page shows ------------------------------------------------
    def last_year_hours(self, area: str) -> List[Tuple[datetime, float]]:
        """The latest 365 days of hourly prices with data (oldest first)."""
        h = self.electricity(area)
        if not h:
            return []
        last = max(t for t in h if t <= self.now()) if any(t <= self.now() for t in h) else max(h)
        first = last - timedelta(days=365) + timedelta(hours=1)
        return sorted((t, v) for t, v in h.items() if first <= t <= last)

    def averages(self, area: str) -> Dict[str, Any]:
        """Averages the bill calculator offers: last 30 days, last 12 months, 3- and 5-year."""
        now = self.now()
        h = {t: v for t, v in self.electricity(area).items() if t <= now}
        g = {d: v for d, v in self.gas().items() if d <= now.date()}
        out: Dict[str, Any] = {}
        for key, days in (("30d", 30), ("12m", 365), ("3y", 3 * 365), ("5y", 5 * 365)):
            t0 = now - timedelta(days=days)
            ev = [v for t, v in h.items() if t >= t0]
            gv = [v for d, v in g.items() if d >= t0.date()]
            span_e = (max(h) - min(h)).days if h else 0
            span_g = (max(g) - min(g)).days if g else 0
            out[key] = {"electricity": mean(ev) if ev and span_e >= days * 0.9 else None,
                        "gas": mean(gv) if gv and span_g >= days * 0.9 else None,
                        "n_hours": len(ev), "n_days": len(gv)}
        return out

    def summary(self, area: str) -> Dict[str, Any]:
        if area not in AREAS:
            raise ValueError("area must be DK1 or DK2")
        if not self.available(area):
            return {"available": False, "area": area, "area_name": AREA_NAMES[area], "sources": SOURCES}
        now = self.now()
        h = self.electricity(area)
        g = self.gas()
        past_h = {t: v for t, v in h.items() if t <= now}
        latest_hour = max(past_h) if past_h else None
        latest_day_g = max(d for d in g if d <= now.date()) if any(d <= now.date() for d in g) else None
        mon_e = monthly_means(past_h, lambda t: t.astimezone(DK_TZ).strftime("%Y-%m"))
        mon_g = monthly_means({d: v for d, v in g.items() if d <= now.date()}, lambda d: d.strftime("%Y-%m"))
        # daily view for the last 90 days
        d0 = (now - timedelta(days=90)).date()
        day_e: Dict[str, List[float]] = {}
        for t, v in past_h.items():
            dl = t.astimezone(DK_TZ).date()
            if dl >= d0:
                day_e.setdefault(dl.isoformat(), []).append(v)
        daily = [{"day": d, "electricity": sum(v) / len(v), "gas": g.get(date.fromisoformat(d))}
                 for d, v in sorted(day_e.items())]
        # daily neutral gas price, last 90 days (plus any days already published)
        gas_daily = [{"day": d.isoformat(), "price": v, "future": d > now.date()}
                     for d, v in sorted(g.items()) if d >= d0]
        # the next day-ahead prices, if already published (hourly, local time)
        ahead = sorted((t, v) for t, v in h.items() if t > now)
        today_local = now.astimezone(DK_TZ).date()
        today = sorted((t, v) for t, v in h.items() if t.astimezone(DK_TZ).date() == today_local)
        return {
            "available": True, "area": area, "area_name": AREA_NAMES[area], "fetched_at": self.fetched_at(area),
            "latest": {"electricity_hour": latest_hour.isoformat() if latest_hour else None,
                       "electricity": past_h.get(latest_hour) if latest_hour else None,
                       "gas_day": latest_day_g.isoformat() if latest_day_g else None,
                       "gas": g.get(latest_day_g) if latest_day_g else None},
            "averages": self.averages(area),
            "monthly": [{"month": m, "electricity": e,
                         "gas": next((v for mm, v, _ in mon_g if mm == m), None)} for m, e, _ in mon_e],
            "daily": daily,
            "gas_daily": gas_daily,
            "today": [{"hour": t.astimezone(DK_TZ).strftime("%H:%M"), "price": v} for t, v in today],
            "ahead": [{"time": t.astimezone(DK_TZ).isoformat(timespec="minutes"), "price": v} for t, v in ahead][:48],
            "ranges": self.mc_ranges(area),
            "sources": SOURCES,
            "units": {"electricity": "DKK/MWh (day-ahead, excl. tariffs and taxes)",
                      "gas": "DKK/MWh, upper heating value (neutral gas price, excl. tariffs and taxes)"},
        }

    def mc_ranges(self, area: str, windows: Sequence[int] = (3, 5)) -> Dict[str, Any]:
        """Spread of 12-month average prices, for the Monte Carlo ranges.
        A 10-year contract is exposed to the price LEVEL, not to hourly noise,
        so the statistic is the 12-month rolling average, taken every month."""
        now = self.now()
        past_h = {t: v for t, v in self.electricity(area).items() if t <= now}
        g = {d: v for d, v in self.gas().items() if d <= now.date()}
        mon_e = monthly_means(past_h, lambda t: t.astimezone(DK_TZ).strftime("%Y-%m"))
        mon_g = monthly_means(g, lambda d: d.strftime("%Y-%m"))
        roll_e, roll_g = rolling_annual(mon_e), rolling_annual(mon_g)
        out: Dict[str, Any] = {}
        for w in windows:
            cutoff = f"{now.year - w:04d}-{now.month:02d}"
            res: Dict[str, Any] = {"years": w}
            for name, roll in (("electricity", roll_e), ("gas", roll_g)):
                xs = [v for m, v in roll if m > cutoff]
                if len(xs) < 12:
                    res[name] = None
                    continue
                mu = mean(xs)
                p5, p50, p95 = percentile(xs, 0.05), percentile(xs, 0.5), percentile(xs, 0.95)
                res[name] = {"mean": mu, "p5": p5, "p50": p50, "p95": p95, "n": len(xs),
                             "from": next(m for m, _ in roll if m > cutoff), "to": roll[-1][0],
                             "delta_low": p5 - mu, "delta_high": p95 - mu}
            me = {m: v for m, v, _ in mon_e if m > cutoff}
            mg = {m: v for m, v, _ in mon_g if m > cutoff}
            common = sorted(set(me) & set(mg))
            res["correlation_monthly"] = correlation([me[m] for m in common], [mg[m] for m in common])
            res["months"] = len(common)
            out[str(w)] = res
        return out


# ---------------------------------------------------------------------------
# Grid-company tariffs (DatahubPricelist)
# ---------------------------------------------------------------------------
class TariffStore:
    """Grid companies and their tariffs, cached for a day."""

    def __init__(self, folder: Path, fetcher: Optional[Fetcher] = None, now: Optional[Callable[[], datetime]] = None):
        self.folder = Path(folder)
        self.fetcher = fetcher
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()

    def _cached(self, name: str, max_age_h: float, build: Callable[[], Any], refresh: bool = False) -> Any:
        p = self.folder / f"{name}.json"
        with self._lock:
            if p.exists() and not refresh:
                try:
                    d = json.loads(p.read_text())
                    age = (self.now() - datetime.fromisoformat(d["fetched_at"])).total_seconds() / 3600
                    if age < max_age_h:
                        return d["data"]
                except (OSError, ValueError, KeyError):
                    pass
            try:
                data = build()
            except MarketDataError:
                if p.exists():  # offline: serve the last copy whatever its age
                    return json.loads(p.read_text())["data"]
                raise
            self.folder.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"fetched_at": self.now().isoformat(timespec="seconds"), "data": data}))
            return data

    def grid_owners(self, refresh: bool = False) -> List[Dict[str, str]]:
        def build():
            start = (self.now() - timedelta(days=400)).strftime("%Y-%m-%d")
            recs = fetch_records("DatahubPricelist", {"start": start, "filter": json.dumps({"ChargeType": ["D03"]}),
                                                      "columns": "ChargeOwner,GLN_Number"}, self.fetcher)
            seen: Dict[str, str] = {}
            for r in recs:
                gln = str(r.get("GLN_Number") or "")
                if GLN_RE.match(gln) and gln not in seen:
                    seen[gln] = str(r.get("ChargeOwner") or gln)
            return sorted(({"gln": k, "name": v} for k, v in seen.items()), key=lambda x: x["name"].lower())
        return self._cached("grid_owners", 24, build, refresh)

    def owner_rows(self, gln: str, refresh: bool = False) -> List[Dict[str, Any]]:
        if not GLN_RE.match(gln or ""):
            raise ValueError("gln must be 13 digits")

        def build():
            cols = "ChargeTypeCode,Note,Description,ValidFrom,ValidTo," + ",".join(f"Price{i}" for i in range(1, 25))
            # rows that started in the last 3 years (Danish grid tariffs change at least once a year)
            start = (self.now() - timedelta(days=3 * 365)).strftime("%Y-%m-%d")
            recs = fetch_records("DatahubPricelist", {"start": start,
                                                      "filter": json.dumps({"GLN_Number": [gln], "ChargeType": ["D03"]}),
                                                      "columns": cols, "sort": "ValidFrom desc"}, self.fetcher)
            horizon = (self.now() - timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%S")
            return [r for r in recs if not r.get("ValidTo") or str(r["ValidTo"]) >= horizon]
        return self._cached("tariffs_" + gln, 24, build, refresh)

    def codes(self, gln: str) -> List[Dict[str, Any]]:
        rows = self.owner_rows(gln)
        hours = [t for t, _ in _year_of_hours(self.now())]
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            code = str(r.get("ChargeTypeCode") or "")
            if not code or code in out:
                continue
            out[code] = {"code": code, "note": r.get("Note") or "", "description": r.get("Description") or ""}
        for code, item in out.items():
            prof = tariff_hourly([r for r in rows if r.get("ChargeTypeCode") == code], hours)
            vals = [v for v in prof if v is not None]
            item["average"] = mean(vals)
            item["coverage"] = len(vals) / len(hours) if hours else 0.0
        return sorted(out.values(), key=lambda x: (x["coverage"] < 0.95, x["code"]))

    def tariff_profile(self, gln: str, code: str, hours_utc: Sequence[datetime]) -> List[Optional[float]]:
        if not CODE_RE.match(code or ""):
            raise ValueError("unknown tariff code")
        rows = [r for r in self.owner_rows(gln) if r.get("ChargeTypeCode") == code]
        if not rows:
            raise ValueError("unknown tariff code for this grid company")
        return tariff_hourly(rows, hours_utc)


def _year_of_hours(now: datetime) -> List[Tuple[datetime, None]]:
    end = _hour_floor(now)
    return [(end - timedelta(hours=i), None) for i in range(365 * 24, 0, -1)]


def tariff_hourly(rows: Sequence[Dict[str, Any]], hours_utc: Sequence[datetime]) -> List[Optional[float]]:
    """Tariff in DKK/MWh for each UTC hour. A row applies from ValidFrom to
    ValidTo (local time); Price1 is 00-01 local; a blank hour price means the
    Price1 value (flat tariff). On overlapping rows the latest ValidFrom wins."""
    parsed = []
    for r in rows:
        try:
            vf = datetime.fromisoformat(str(r["ValidFrom"])[:19]).replace(tzinfo=DK_TZ)
            vt = datetime.fromisoformat(str(r["ValidTo"])[:19]).replace(tzinfo=DK_TZ) if r.get("ValidTo") else None
        except (KeyError, ValueError):
            continue
        p1 = _num(r.get("Price1"))
        prices = [_num(r.get(f"Price{i}")) for i in range(1, 25)]
        prices = [p if p is not None else p1 for p in prices]
        parsed.append((vf, vt, prices))
    parsed.sort(key=lambda x: x[0])
    starts = [vf for vf, _, _ in parsed]
    out: List[Optional[float]] = []
    for t in hours_utc:
        lt = t.astimezone(DK_TZ)
        i = bisect_right(starts, lt) - 1
        val = None
        while i >= 0:  # the latest row that has started; step back if it has already ended
            vf, vt, prices = parsed[i]
            if vt is None or lt < vt:
                p = prices[lt.hour]
                val = p * 1000.0 if p is not None else None
                break
            i -= 1
            if i >= 0 and parsed[i][1] is not None and parsed[i][1] <= lt:
                break  # older rows ended even earlier
        out.append(val)
    return out

#!/usr/bin/env python3
"""Daily automatic update of rates_bundle.json (run by GitHub Actions).

Sources (all public, no login, no API key):
  * Labour Bureau home page    -> CPI-IW (2016=100) monthly index -> bank DA (12th BPS formula)
  * IBJA (ibjarates.com)       -> 22K (916) gold closing rate     -> gold loan valuation rate
  * National Savings Institute -> small savings scheme rates      -> post office calculator

Safety: every value is sanity-checked. If a source fails or a value looks wrong,
the old value is kept and the problem is written to problems.md (the workflow
turns that into a GitHub issue, which emails the repo owner).

Standard library only.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import math
import os
import re
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / 'rates_bundle.json'
CPI_FILE = ROOT / 'data' / 'cpi_iw.json'
GOLD_FILE = ROOT / 'data' / 'gold_916_pm.json'
PROBLEMS = ROOT / 'problems.md'
SUMMARY = ROOT / 'summary.md'

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36'

# 12th Bipartite Settlement: DA% = quarterly average CPI-IW (2016=100) - 123.03
DA_LINK_POINT = 123.03
DA_MAX_JUMP = 6.0           # percentage points between quarters
GOLD_MAX_MOVE = 0.15        # 15 % vs the value currently published
GOLD_RANGE = (3000, 60000)  # ₹ per gram, 22K
PO_MAX_MOVE = 1.5           # percentage points
PO_RANGE = (2.0, 15.0)

NSI_PAGES = {  # Id_Pk on nsiindia.gov.in -> scheme keys in the bundle
    178: ['ppf'], 179: ['ssy'], 180: ['kvp'], 181: ['scss'], 182: ['nsc'],
    183: ['mis'], 184: ['rd'], 185: ['td1', 'td2', 'td3', 'td5'],
}

MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

problems: list[str] = []
notes: list[str] = []


_contexts: dict[str, ssl.SSLContext] = {}


def _aia_issuer(der: bytes) -> bytes | None:
    """Download the issuer of a certificate from its AIA 'CA Issuers' URL."""
    out = subprocess.run(['openssl', 'x509', '-inform', 'DER', '-noout', '-ext', 'authorityInfoAccess'],
                         input=der, capture_output=True).stdout.decode()
    m = re.search(r'CA Issuers - URI:(\S+)', out)
    if not m:
        return None
    with urllib.request.urlopen(m.group(1), timeout=30) as r:
        data = r.read()
    if data.startswith(b'-----BEGIN'):
        data = ssl.PEM_cert_to_DER_cert(data.decode())
    return data


def _issuer_context(host: str) -> ssl.SSLContext:
    """Some government servers do not send their intermediate certificates.
    Browsers fetch them from the URL inside each certificate (AIA); do the same,
    walking up to 3 levels until the chain reaches a root this machine trusts.
    The connection is then verified normally."""
    raw = ssl.create_default_context()
    raw.check_hostname = False
    raw.verify_mode = ssl.CERT_NONE  # only to read the site certificate; nothing is trusted from it
    with socket.create_connection((host, 443), timeout=30) as sock, raw.wrap_socket(sock, server_hostname=host) as tls:
        cert = tls.getpeercert(binary_form=True)
    pems: list[str] = []
    for _ in range(3):
        cert = _aia_issuer(cert)
        if cert is None:
            break
        pems.append(ssl.DER_cert_to_PEM_cert(cert))
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cadata=''.join(pems))
        try:
            with socket.create_connection((host, 443), timeout=30) as sock, ctx.wrap_socket(sock, server_hostname=host):
                return ctx
        except ssl.SSLCertVerificationError:
            continue
    raise ssl.SSLError(f'{host}: could not build a trusted certificate chain')


def fetch(url: str) -> str:
    host = urllib.parse.urlparse(url).hostname or ''
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en'})
    try:
        with urllib.request.urlopen(req, timeout=40, context=_contexts.get(host)) as r:
            return r.read().decode('utf-8', 'ignore')
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLCertVerificationError) or host in _contexts:
            raise
    _contexts[host] = _issuer_context(host)
    with urllib.request.urlopen(req, timeout=40, context=_contexts[host]) as r:
        return r.read().decode('utf-8', 'ignore')


def page_text(h: str) -> str:
    h = re.sub(r'(?is)<(script|style).*?</\1>', ' ', h)
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', h)))


def today_ist() -> dt.date:
    override = os.environ.get('TODAY')  # for tests
    return dt.date.fromisoformat(override) if override else dt.datetime.now(IST).date()


def load(p: Path, default):
    return json.loads(p.read_text()) if p.exists() else default


def save(p: Path, data) -> None:
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n')


# --------------------------------------------------------------------- DA

def parse_cpi(h: str) -> dict[str, float]:
    """Monthly all-India CPI-IW rows from the Labour Bureau home page."""
    i = h.find('Base Year 2016 = 100')
    block = h[i:i + 4000] if i >= 0 else ''
    rows = re.findall(r'>\s*([A-Z][a-z]{2})-(\d{4})\s*<\s*/div>\s*<div[^>]*>\s*(\d{2,3}\.\d)\s*<', block)
    out = {f'{y}-{MONTHS.index(m) + 1:02d}': float(v) for m, y, v in rows if m in MONTHS}
    if not out:  # fallback: banner "155.5 CPI(IW) for September-2026"
        m = re.search(r'(\d{2,3}\.\d)\s*CPI\s*\(IW\)\s*for\s*([A-Za-z]+)-(\d{4})', page_text(h))
        if m and m.group(2)[:3] in MONTHS:
            out[f'{m.group(3)}-{MONTHS.index(m.group(2)[:3]) + 1:02d}'] = float(m.group(1))
    return out


def quarter_start(d: dt.date) -> dt.date:
    """DA quarters start on 1 Feb, 1 May, 1 Aug, 1 Nov."""
    m = d.month
    start_m = ((m - 2) // 3) * 3 + 2 if m >= 2 else 11
    year = d.year if m >= 2 else d.year - 1
    return dt.date(year, start_m, 1)


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    return dt.date(d.year + y, m + 1, 1)


def cpi_months_for(q: dt.date) -> list[str]:
    """Nov–Jan DA uses Jul, Aug, Sep CPI: the 3 months ending 2 months before."""
    return [add_months(q, k).strftime('%Y-%m') for k in (-4, -3, -2)]


def period_label(q: dt.date) -> str:
    end = add_months(q, 2)
    return f'{MONTHS[q.month - 1]} {q.year} – {MONTHS[end.month - 1]} {end.year}'


def da_for(q: dt.date, cpi: dict[str, float]) -> tuple[float, float] | None:
    ms = cpi_months_for(q)
    if not all(m in cpi for m in ms):
        return None
    avg = math.floor(sum(cpi[m] for m in ms) / 3 * 100 + 1e-9) / 100  # truncated, as IBA does
    return avg, round(avg - DA_LINK_POINT, 2)


def update_da(rates: dict, today: dt.date) -> None:
    cpi = load(CPI_FILE, {})
    try:
        fresh = parse_cpi(fetch('https://labourbureau.gov.in/'))
    except Exception as e:  # noqa: BLE001
        problems.append(f'Labour Bureau (CPI-IW) could not be read: {e}')
        fresh = {}
    if not fresh and not problems:
        problems.append('Labour Bureau page loaded but no CPI-IW values were found (page layout changed?).')
    for k, v in fresh.items():
        if not 100 <= v <= 400:
            problems.append(f'CPI-IW {k} = {v} is outside the expected range; ignored.')
            continue
        if k in cpi and abs(cpi[k] - v) > 0.001:
            notes.append(f'CPI-IW {k} revised {cpi[k]} -> {v}.')
        cpi[k] = v
    save(CPI_FILE, dict(sorted(cpi.items())))

    sal = rates['salary']
    history = {h['period']: h for h in sal.get('daHistory', [])}
    # Recompute every quarter we have CPI for (keeps seeded older quarters).
    q = dt.date(2022, 11, 1)
    while q <= quarter_start(today):
        r = da_for(q, cpi)
        if r:
            avg, da = r
            history[period_label(q)] = {'period': period_label(q), 'percent': da, 'cpiAverage': avg, 'start': q.isoformat()}
        q = add_months(q, 3)
    ordered = sorted(history.values(), key=lambda h: h.get('start', ''), reverse=True)

    current = next((h for h in ordered if h.get('start', '') <= today.isoformat()), None)
    if current is None:
        problems.append('No DA could be determined for the current quarter.')
        return
    old = float(sal['daPercent'])
    new = float(current['percent'])
    if abs(new - old) > DA_MAX_JUMP:
        problems.append(f'DA would change from {old}% to {new}% (more than {DA_MAX_JUMP} points). Not published; please check.')
        return
    if current.get('start') != quarter_start(today).isoformat():
        notes.append(f'CPI for {period_label(quarter_start(today))} not complete yet; keeping DA {new}% of {current["period"]}.')
    sal['daPercent'] = new
    sal['daPeriod'] = current['period']
    sal['daHistory'] = [{'period': h['period'], 'percent': h['percent']} | ({'start': h['start']} if 'start' in h else {})
                        for h in ordered]
    nxt = add_months(quarter_start(today), 3)
    nr = da_for(nxt, cpi)
    sal['daNext'] = {'period': period_label(nxt), 'percent': nr[1]} if nr else None
    notes.append(f'DA {new}% ({current["period"]})' + (f'; next quarter {nr[1]}%' if nr else ''))


# ------------------------------------------------------------------- Gold

def parse_gold_pm(h: str) -> dict[str, int]:
    """IBJA 'Previous Dates Rate' PM table: date -> 22K (916) price per 10 g."""
    k = h.find('id="tab-pm"')
    if k < 0:
        return {}
    seg = h[k:k + 40000]
    rows = re.findall(r'<strong>\s*(\d{2})/(\d{2})/(\d{4})\s*</strong>.*?data-label="Gold 916"\s*>\s*(\d+)', seg, re.S)
    return {f'{y}-{m}-{d}': int(v) for d, m, y, v in rows}


def update_gold(rates: dict, today: dt.date) -> None:
    hist = {k: int(v) for k, v in load(GOLD_FILE, {}).items()}
    try:
        fresh = parse_gold_pm(fetch('https://ibjarates.com/'))
    except Exception as e:  # noqa: BLE001
        problems.append(f'IBJA gold rates could not be read: {e}')
        return
    if not fresh:
        problems.append('IBJA page loaded but no 22K (916) closing rates were found (page layout changed?).')
        return
    hist.update(fresh)
    cutoff = (today - dt.timedelta(days=60)).isoformat()
    hist = {k: v for k, v in sorted(hist.items()) if k >= cutoff}
    save(GOLD_FILE, hist)

    past = {k: v for k, v in hist.items() if k < today.isoformat()}
    if not past:
        problems.append('No previous-day gold closing rate available.')
        return
    prev_day = max(past)
    window = [v for k, v in past.items() if k >= (today - dt.timedelta(days=30)).isoformat()]
    avg30 = sum(window) / len(window)
    per_gram = round(min(past[prev_day], avg30) / 10)
    if not GOLD_RANGE[0] <= per_gram <= GOLD_RANGE[1]:
        problems.append(f'Gold rate ₹{per_gram}/g is outside the expected range; not published.')
        return
    g = rates['goldLoan']
    old = float(g.get('defaultRate22k') or per_gram)
    if old and abs(per_gram - old) / old > GOLD_MAX_MOVE and g.get('rateDate'):
        problems.append(f'Gold rate would move from ₹{old:.0f} to ₹{per_gram}/g (over {GOLD_MAX_MOVE:.0%}). Not published; please check.')
        return
    basis = 'previous day close' if past[prev_day] <= avg30 else f'{len(window)}-day average'
    d = dt.date.fromisoformat(prev_day)
    g['defaultRate22k'] = per_gram
    g['rateDate'] = prev_day
    g['rateNote'] = (f'IBJA 22K: lower of previous close ({d:%d-%m-%Y}) and '
                     f'{len(window)}-day average; used {basis}')
    notes.append(f'Gold 22K ₹{per_gram}/g ({basis}, {len(window)} trading days in window)')


# ------------------------------------------------------- Post office rates

DATE_RX = r'(\d{1,2})[./-](\d{1,2})[./-](\d{4})'


def parse_nsi(h: str) -> tuple[dt.date, list[float]] | None:
    """Last 'DATE to DATE rate [rate…]' row of an NSI 'Interest Rate Since Inception' page."""
    t = page_text(h)
    a = t.find('Interest Rate Since Inception')
    t = t[a:] if a >= 0 else t
    b = t.find('Back to Top')
    t = t[:b] if b >= 0 else t
    rows = re.findall(DATE_RX + r'\s*(?:to|TO|To)\s*' + DATE_RX + r'\s+((?:\d{1,2}\.\d{1,2}(?![\d.])\s*)+)', t)
    if not rows:
        return None
    *_, d2, m2, y2, rs = rows[-1]
    try:
        end = dt.date(int(y2), int(m2), int(d2))
    except ValueError:  # e.g. "31.06.2019" typos on old rows
        return None
    return end, [float(x) for x in rs.split()]


def update_post_office(rates: dict, today: dt.date) -> None:
    po = rates['postOffice']
    schemes = po['schemes']
    valid_to: set[dt.date] = set()
    for pk, keys in NSI_PAGES.items():
        try:
            parsed = parse_nsi(fetch(f'https://www.nsiindia.gov.in/InternalPage.aspx?Id_Pk={pk}'))
        except Exception as e:  # noqa: BLE001
            problems.append(f'NSI page {pk} ({", ".join(keys)}) could not be read: {e}')
            continue
        if not parsed or len(parsed[1]) < len(keys):
            problems.append(f'NSI page {pk} ({", ".join(keys)}): rate table not found (layout changed?).')
            continue
        end, values = parsed
        if end < today:
            if (today - end).days > 20:
                problems.append(f'NSI page {pk} ({", ".join(keys)}) still shows rates valid only to {end:%d-%m-%Y}.')
            continue
        valid_to.add(end)
        for key, val in zip(keys, values):
            old = float(schemes[key]['rate'])
            if not PO_RANGE[0] <= val <= PO_RANGE[1] or abs(val - old) > PO_MAX_MOVE:
                problems.append(f'{schemes[key]["name"]}: {old}% -> {val}% looks wrong; not published.')
                continue
            if val != old:
                notes.append(f'{schemes[key]["name"]}: {old}% -> {val}%')
            schemes[key]['rate'] = val
            if key == 'kvp':  # doubling period follows the rate (annual compounding)
                schemes[key]['maturityMonths'] = round(12 * math.log(2) / math.log(1 + val / 100))
    if valid_to:
        po['period'] = f'valid to {min(valid_to):%d-%m-%Y}'
        notes.append(f'Post office rates {po["period"]}')


# ------------------------------------------------------------------- main

def main() -> int:
    today = today_ist()
    bundle = load(BUNDLE, None)
    if not bundle or 'rates' not in bundle:
        print('rates_bundle.json missing or broken', file=sys.stderr)
        return 1
    rates = bundle['rates']
    before = json.dumps(rates, sort_keys=True)

    for step in (update_da, update_gold, update_post_office):
        try:
            step(rates, today)
        except Exception as e:  # noqa: BLE001 – one source must never block the others
            problems.append(f'{step.__name__} crashed: {e!r}')

    changed = json.dumps(rates, sort_keys=True) != before
    if changed:
        rates['lastUpdated'] = dt.datetime.now(IST).strftime('%Y-%m-%dT%H:%M')
        save(BUNDLE, bundle)

    SUMMARY.write_text('\n'.join(['## Rates update ' + today.isoformat(),
                                  f'Bundle changed: **{changed}**', ''] + [f'- {n}' for n in notes]
                                 + (['', '### Problems'] + [f'- {p}' for p in problems] if problems else [])) + '\n')
    if problems:
        PROBLEMS.write_text('\n'.join(f'- {p}' for p in problems) + '\n')
    elif PROBLEMS.exists():
        PROBLEMS.unlink()
    print(SUMMARY.read_text())
    return 0


if __name__ == '__main__':
    sys.exit(main())

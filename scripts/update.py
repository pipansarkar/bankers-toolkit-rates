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
import http.cookiejar
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / 'rates_bundle.json'
CPI_FILE = ROOT / 'data' / 'cpi_iw.json'
GOLD_FILE = ROOT / 'data' / 'gold_916_pm.json'
MANUAL = ROOT / 'manual.json'
WATCH_STATE = ROOT / 'data' / 'watch_seen.json'
WATCH_PENDING = ROOT / 'data' / 'watch_pending.json'
DIGEST = ROOT / 'digest.md'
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



# ------------------------------------------------------- Pensioner DR
# IBA orders (Feb–Jul and Aug–Jan) under Regulation 37, Bank Employees' Pension Regulations 1995.
# Parts I–VII: slabs of 4 points of the CPI-IW 1960 series over a base index, × % per slab,
#              decimals beyond the 2nd ignored. Part VIII: points over 123.03 (2016 series).
CPI_1960_FACTOR = 2.88 * 4.63 * 4.93   # linking factors 2016→2001→1982→1960
DR_PARTS = [  # label, retired on or after, base (1960 series), % per slab
    ('Part I', '01-01-1986 to 31-10-1992 / 30-06-1993', 600, 0.67),
    ('Part II', '01-11-1992 / 01-07-1993', 1148, 0.35),
    ('Part III', '01-04-1998', 1684, 0.24),
    ('Part IV', '01-11-2002', 2288, 0.18),
    ('Part V', '01-11-2007', 2836, 0.15),
    ('Part VI', '01-11-2012', 4440, 0.10),
    ('Part VII', '01-11-2017', 6352, 0.07),
]
DR_MAX_REL_MOVE = 0.10


def dr_period_start(d: dt.date) -> dt.date:
    """DR periods: 1 Feb – 31 Jul and 1 Aug – 31 Jan."""
    if 2 <= d.month <= 7:
        return dt.date(d.year, 2, 1)
    return dt.date(d.year if d.month >= 8 else d.year - 1, 8, 1)


def dr_rates(period: dt.date, cpi: dict[str, float]) -> list[dict] | None:
    months = cpi_months_for(period)  # same CPI quarter as the Feb / Aug DA
    if not all(m in cpi for m in months):
        return None
    avg2016 = math.floor(sum(cpi[m] for m in months) / 3 * 100 + 1e-9) / 100
    avg1960 = math.floor(sum(round(cpi[m] * CPI_1960_FACTOR, 2) for m in months) / 3 * 100 + 1e-9) / 100
    out = []
    for part, since, base, per in DR_PARTS:
        slabs = math.floor((avg1960 - base) / 4)
        out.append({'part': part, 'since': since, 'percent': round(slabs * per, 2), 'slabs': slabs})
    out.append({'part': 'Part VIII', 'since': '01-11-2022', 'percent': round(avg2016 - DA_LINK_POINT, 2),
                'points': round(avg2016 - DA_LINK_POINT, 2)})
    return out


def dr_label(p: dt.date) -> str:
    end = add_months(p, 5)
    return f'{MONTHS[p.month - 1]} {p.year} – {MONTHS[end.month - 1]} {end.year}'


def update_dr(rates: dict, today: dt.date) -> None:
    cpi = load(CPI_FILE, {})
    period = dr_period_start(today)
    new = dr_rates(period, cpi)
    if new is None:
        problems.append(f'Pensioner DR for {dr_label(period)}: CPI-IW months {cpi_months_for(period)} not all available.')
        return
    ret = rates['retirement']
    old = {c['part']: c['percent'] for c in ret.get('drCategories', [])}
    for c in new:
        o = old.get(c['part'])
        if o and abs(c['percent'] - o) > max(6.0, o * DR_MAX_REL_MOVE):
            problems.append(f'Pensioner DR {c["part"]} would change {o}% -> {c["percent"]}%; not published, please check.')
            return
    ret['drCategories'] = [{'part': c['part'], 'since': c['since'], 'percent': c['percent']} for c in new]
    ret['drPeriod'] = dr_label(period)
    ret['drPercent'] = new[-1]['percent']  # default: retired on or after 01-11-2022
    notes.append(f'Pensioner DR {dr_label(period)}: ' + ', '.join(f'{c["part"]} {c["percent"]}%' for c in new))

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




# ------------------------------------------------------ Bank holidays (RBI)
RBI_HOLIDAY_URL = 'https://www.rbi.org.in/Scripts/HolidayMatrixDisplay.aspx'
RBI_OFFICE_STATE = {
    'Agartala': 'Tripura', 'Ahmedabad': 'Gujarat', 'Aizawl': 'Mizoram', 'Belapur': 'Maharashtra (Navi Mumbai)',
    'Bengaluru': 'Karnataka', 'Bhopal': 'Madhya Pradesh', 'Bhubaneswar': 'Odisha', 'Chandigarh': 'Chandigarh, Punjab, Haryana',
    'Chennai': 'Tamil Nadu', 'Dehradun': 'Uttarakhand', 'Gangtok': 'Sikkim', 'Guwahati': 'Assam', 'Hyderabad': 'Telangana',
    'Imphal': 'Manipur', 'Itanagar': 'Arunachal Pradesh', 'Jaipur': 'Rajasthan', 'Jammu': 'Jammu & Kashmir (Jammu)',
    'Kanpur': 'Uttar Pradesh (Kanpur)', 'Kochi': 'Kerala (Kochi)', 'Kohima': 'Nagaland', 'Kolkata': 'West Bengal',
    'Lucknow': 'Uttar Pradesh', 'Mumbai': 'Maharashtra', 'Nagpur': 'Maharashtra (Nagpur)', 'New Delhi': 'Delhi',
    'Panaji': 'Goa', 'Patna': 'Bihar', 'Raipur': 'Chhattisgarh', 'Ranchi': 'Jharkhand', 'Shillong': 'Meghalaya',
    'Shimla': 'Himachal Pradesh', 'Srinagar': 'Jammu & Kashmir (Srinagar)', 'Thiruvananthapuram': 'Kerala',
    'Vijayawada': 'Andhra Pradesh',
}


def parse_holiday_month(h: str) -> tuple[str, dict[str, list[int]], dict[int, list[str]]] | None:
    """RBI holiday matrix for one month: (label, office -> days, day -> holiday names)."""
    m = re.search(r'<table[^>]*class="tablebgforholiday"[^>]*>(.*?)</table>', h, re.S)
    if not m:
        return None
    table = m.group(1)
    head = re.findall(r'<th[^>]*>\s*<span[^>]*>\s*([^<]+?)\s*</span>\s*</th>', table)
    if not head:
        return None
    label, days = head[0], [int(d) for d in head[1:] if d.strip().isdigit()]
    offices: dict[str, list[int]] = {}
    for row in re.findall(r'<tr>(.*?)</tr>', table, re.S)[1:]:
        cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.S)
        if not cells:
            continue
        name = page_text(cells[0]).strip()
        hits = [days[i] for i, c in enumerate(cells[1:]) if i < len(days) and '•' in c]
        offices[name] = hits
    names: dict[int, list[str]] = {}
    d = re.search(r'Holiday Description(.*?)</table>', h, re.S)
    if d:
        for desc, day in re.findall(r'<td[^>]*>\s*([^<]+?)\s*</td>\s*<td[^>]*>\s*(\d{1,2})\s*</td>', d.group(1)):
            names.setdefault(int(day), []).append(html.unescape(desc).strip())
    return label, offices, names


def fetch_holiday_month(year: int, month: int) -> str:
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    page = op.open(urllib.request.Request(RBI_HOLIDAY_URL, headers={'User-Agent': UA}), timeout=60).read().decode('utf-8', 'ignore')
    form = {k: html.unescape(v) for k, v in re.findall(r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', page)}
    form.update({'drRegionalOffice': '0', 'drMonth': str(month), 'drYear': str(year), 'btnGo': 'GO'})
    req = urllib.request.Request(RBI_HOLIDAY_URL, data=urllib.parse.urlencode(form).encode(),
                                 headers={'User-Agent': UA, 'Content-Type': 'application/x-www-form-urlencoded', 'Referer': RBI_HOLIDAY_URL})
    return op.open(req, timeout=60).read().decode('utf-8', 'ignore')


def update_holidays(rates: dict, today: dt.date) -> None:
    current = rates.get('holidays') or {}
    if current.get('updated') and (today - dt.date.fromisoformat(current['updated'])).days < 7 and not os.environ.get('HOLIDAYS_NOW'):
        return  # weekly is enough
    per_office: dict[str, list[list[str]]] = {}
    months_ok = 0
    start = dt.date(today.year, 1, 1)
    for k in range(12 + today.month):  # Jan of this year to 12 months ahead
        mdate = add_months(start, k)
        try:
            parsed = parse_holiday_month(fetch_holiday_month(mdate.year, mdate.month))
        except Exception as e:  # noqa: BLE001
            if mdate <= today:
                problems.append(f'RBI holidays {mdate:%b %Y} could not be read: {e}')
            continue
        if not parsed:
            continue  # not published yet
        label, offices, names = parsed
        if not label.startswith(MONTHS[mdate.month - 1]):
            continue  # RBI returned a different month (future month not yet published)
        months_ok += 1
        for office, days in offices.items():
            for d in days:
                per_office.setdefault(office, []).append(
                    [dt.date(mdate.year, mdate.month, d).isoformat(), ' / '.join(dict.fromkeys(names.get(d, ['Bank holiday'])))])
    if months_ok < 3 or len(per_office) < 20:
        problems.append(f'RBI holiday list looks incomplete ({months_ok} months, {len(per_office)} offices); keeping the previous list.')
        return
    rates['holidays'] = {
        '_source': 'RBI holiday matrix (Negotiable Instruments Act holidays) by RBI regional office.',
        'updated': today.isoformat(),
        'states': {o: RBI_OFFICE_STATE.get(o, o) for o in sorted(per_office)},
        'offices': {o: sorted(v) for o, v in sorted(per_office.items())},
    }
    notes.append(f'Bank holidays: {months_ok} months, {len(per_office)} RBI offices')

# --------------------------------------------------- Manual overrides
def merge_patch(target, patch):
    """RFC 7386 JSON merge patch: objects merge, everything else replaces, null deletes."""
    if not isinstance(patch, dict):
        return patch
    if not isinstance(target, dict):
        target = {}
    for k, v in patch.items():
        if k.startswith('_'):
            continue  # help text in manual.json
        if v is None:
            target.pop(k, None)
        else:
            target[k] = merge_patch(target.get(k), v)
    return target


def apply_manual(bundle: dict) -> None:
    if not MANUAL.exists():
        return
    try:
        patch = json.loads(MANUAL.read_text())
    except json.JSONDecodeError as e:
        problems.append(f'manual.json is not valid JSON (line {e.lineno}, column {e.colno}: {e.msg}). '
                        'Your last edit was NOT published; fix the file and it will publish automatically.')
        raise
    for section in ('rates', 'products', 'limits'):
        if section in patch:
            bundle[section] = merge_patch(bundle.get(section, {}), patch[section])


def _num(x, path):
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        raise ValueError(f'{path} must be a number, got {x!r}')
    return x


def validate_bundle(b: dict) -> None:
    """Mirror of AppConfig.validate() in the app: a bundle the app would reject must never be published."""
    r, p, lim = b['rates'], b['products'], b['limits']
    assert isinstance(r['lastUpdated'], str)
    sal = r['salary']
    for k in ('daPercent', 'npsEmployeePercent', 'npsEmployerPercent', 'pfPercent', 'defaultProfessionalTax'):
        _num(sal[k], f'salary.{k}')
    assert isinstance(sal['daPeriod'], str) and isinstance(sal['daHistory'], list)
    assert sal['hraPercent'] and all(_num(v, 'salary.hraPercent') >= 0 for v in sal['hraPercent'].values())
    assert sal['scales']
    for sc in sal['scales']:
        _num(sc['start'], 'scale.start'); _num(sc['specialAllowancePercent'], 'scale.SA')
        for seg in sc['segments']:
            _num(seg[0], 'scale.segment'); _num(seg[1], 'scale.segment')
    ret = r['retirement']
    for k in ('retirementAge', 'gratuityCap', 'pensionQualifyingYearsForFull', 'pensionMinQualifyingYears',
              'pensionPercentOfAvgPay', 'familyPensionPercent', 'drPercent', 'defaultCommutationFactor'):
        _num(ret[k], f'retirement.{k}')
    dep = r['deposits']
    for k in ('tdsRatePercent', 'tdsRateNoPanPercent', 'tdsThresholdGeneral', 'tdsThresholdSenior', 'defaultFdRate', 'seniorExtraPercent'):
        _num(dep[k], f'deposits.{k}')
    for sid in ('td1', 'td2', 'td3', 'td5', 'rd', 'mis', 'scss', 'ppf', 'ssy', 'nsc', 'kvp'):
        sch = r['postOffice']['schemes'][sid]
        assert isinstance(sch['name'], str)
        _num(sch['rate'], f'postOffice.{sid}.rate')
    g = r['goldLoan']
    assert g['ltvTiers']
    for t in g['ltvTiers']:
        _num(t['ltvPercent'], 'goldLoan.ltvTiers')
    _num(g['defaultRate22k'], 'goldLoan.defaultRate22k'); _num(g['defaultInterestRate'], 'goldLoan.defaultInterestRate')
    assert r['denominations']
    for k in ('npa', 'pmegp', 'tat', 'noteRefund', 'leave', 'lfc', 'incomeTax', 'housingLtv'):
        assert isinstance(r[k], dict), f'missing {k}'
    it = r['incomeTax']
    for regime in ('new', 'old'):
        _num(it[regime]['standardDeduction'], f'incomeTax.{regime}.standardDeduction')
    assert isinstance(r['branchTargets'], list)
    assert p['products'] and all(isinstance(x['title'], str) for x in p['products'])
    assert lim['items'] and isinstance(lim['lastUpdated'], str)


# ---------------------------------------------------- Circular watcher
WATCH_FEEDS = {
    'RBI notification': 'https://rbi.org.in/notifications_rss.xml',
    'RBI press release': 'https://rbi.org.in/pressreleases_rss.xml',
    'AIBEA': 'https://aibea.in/feed/',
}
WATCH_RULES = [  # (regex on title + description, app area to check)
    (r'know your customer|\bkyc\b', 'KYC rules (RBI & Tax Limits) and account cards'),
    (r'gold|silver collateral', 'Gold loan LTV tiers and gold loan card'),
    (r'kisan|\bkcc\b|agricultur|crop|interest subvention', 'KCC card and agri limits'),
    (r'msme|micro and small|micro, small|mudra', 'MUDRA card and MSE limits'),
    (r'deposit|dicgc|unclaimed|inoperative|nominat', 'Deposit rules, FD/RD, nomination'),
    (r'locker|safe deposit|safe custody', 'Locker rules'),
    (r'ombudsman|grievance|compensation|turn ?around|failed transaction|unauthori[sz]ed|fraud|mule', 'Failed txn & fraud tool, complaint rules'),
    (r'\brtgs\b|\bneft\b|\bimps\b|\bupi\b|payment system', 'Payment limits'),
    (r'housing|home loan|loan[- ]to[- ]value', 'Housing LTV / loan eligibility'),
    (r'prepayment|foreclosure|floating rate|equated monthly|\bemi\b|interest rate reset', 'Rate change and prepayment tools'),
    (r'asset classification|non-performing|provisioning|\birac\b|special mention', 'NPA & provisioning tool'),
    (r'policy repo|monetary policy statement|repo rate', 'Repo-linked loan rates (EMI, rate change)'),
    (r'banknote|bank note|soiled|mutilated|note refund|counterfeit|coin', 'Note refund and counter rules'),
    (r'deceased|claim settlement', 'Deceased claim rule'),
    (r'regional rural bank', 'RRB-specific directions'),
    (r'bipartite|wage revision|salary revision|pay scale|special allowance|house rent|joint note|dearness relief|pension|\bpli\b', 'Pay scales / HRA / pension (manual.json)'),
]
WATCH_SKIP = r'auction|treasury bill|state government securities|government securities|money market|variable rate|\bvrr\b|\bvrrr\b|monetary penalty|imposes|penalty on|section 35a|cancels the certificate|lending operations|reserve money|weekly statistical'


def parse_feed(xml: str) -> list[dict]:
    items = []
    for it in re.findall(r'<item>(.*?)</item>', xml, re.S):
        def tag(n):
            m = re.search(rf'<{n}>(.*?)</{n}>', it, re.S)
            v = m.group(1) if m else ''
            v = re.sub(r'^<!\[CDATA\[|\]\]>$', '', v.strip())
            return html.unescape(re.sub(r'<[^>]+>', ' ', v)).strip()
        items.append({'title': re.sub(r'\s+', ' ', tag('title')), 'link': tag('link'), 'date': tag('pubDate'),
                      'text': re.sub(r'\s+', ' ', tag('description'))[:2000]})
    return items


def watch_circulars(today: dt.date) -> None:
    seen = set(load(WATCH_STATE, []))
    first_run = not seen
    pending = load(WATCH_PENDING, [])
    for source, url in WATCH_FEEDS.items():
        try:
            items = parse_feed(fetch(url))
        except Exception as e:  # noqa: BLE001
            notes.append(f'Circular feed {source} unavailable today ({e}).')
            continue
        for it in items:
            key = it['link'] or it['title']
            if key in seen:
                continue
            seen.add(key)
            if first_run:
                continue  # start watching from now; don't flood with old items
            hay = f"{it['title']} {it['text']}".lower()
            if re.search(WATCH_SKIP, it['title'].lower()):
                continue
            areas = [area for rx, area in WATCH_RULES if re.search(rx, hay)]
            if areas:
                pending.append({'source': source, 'title': it['title'], 'link': it['link'], 'date': it['date'],
                                'areas': sorted(set(areas))})
    save(WATCH_STATE, sorted(seen)[-3000:])
    if pending and (today.weekday() == 0 or os.environ.get('DIGEST_NOW')):
        lines = [f'New circulars from the past week that may affect the app. Check each one; if a value changed, '
                 f'edit `manual.json` here (it publishes automatically).', '']
        for p in pending:
            lines.append(f"- **{p['title']}** ({p['source']}, {p['date']})  \n  {p['link']}  \n  Check: {'; '.join(p['areas'])}")
        DIGEST.write_text('\n'.join(lines) + '\n')
        pending = []
    save(WATCH_PENDING, pending)

# ------------------------------------------------------------------- main

def main() -> int:
    today = today_ist()
    bundle = load(BUNDLE, None)
    if not bundle or 'rates' not in bundle:
        print('rates_bundle.json missing or broken', file=sys.stderr)
        return 1
    original = json.dumps(bundle, sort_keys=True)
    rates = bundle['rates']
    automatic = os.environ.get('MANUAL_ONLY') != '1'

    if automatic:
        for step in (update_da, update_dr, update_gold, update_post_office, update_holidays):
            try:
                step(rates, today)
            except Exception as e:  # noqa: BLE001 – one source must never block the others
                problems.append(f'{step.__name__} crashed: {e!r}')

    candidate = json.loads(json.dumps(bundle))
    try:
        apply_manual(candidate)
        validate_bundle(candidate)
        bundle = candidate
    except json.JSONDecodeError:
        pass  # already reported; publish automatic values without the broken manual edit
    except Exception as e:  # noqa: BLE001
        problems.append(f'manual.json makes the rates invalid ({e}). Your last edit was NOT published; '
                        'the app keeps working with the previous values.')
        validate_bundle(bundle)  # automatic part must still be valid

    changed = json.dumps(bundle, sort_keys=True) != original
    if changed:
        bundle['rates']['lastUpdated'] = dt.datetime.now(IST).strftime('%Y-%m-%dT%H:%M')
        save(BUNDLE, bundle)

    if automatic:
        try:
            watch_circulars(today)
        except Exception as e:  # noqa: BLE001
            notes.append(f'Circular watcher failed: {e!r}')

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

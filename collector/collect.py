"""대시보드용 시장 데이터 수집기 (GitHub Actions에서 10분마다 실행).

브라우저에서 직접 부르기 어려운 출처(CORS 차단, 스크래핑 필요)를 서버 쪽에서 모아
data/market.json 하나로 저장한다. 각 출처는 독립적으로 실패할 수 있고,
실패하면 이전 값을 유지한 채 errors에 기록한다.
"""
import calendar, datetime as dt, json, os, re, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(HERE, '..', 'data'))
OUT = os.path.join(DATA_DIR, 'market.json')
UA = {'User-Agent': 'Mozilla/5.0 (dy-crypto-desk collector)', 'Accept': '*/*'}
STABLES = {'usdt', 'usdc', 'dai', 'fdusd', 'tusd', 'usde', 'usds', 'pyusd', 'usdd', 'busd', 'usd1', 'rlusd', 'usdtb', 'usdf', 'bsc-usd',
           'wbtc', 'weth', 'steth', 'wsteth', 'weeth', 'cbbtc', 'wbeth', 'reth', 'lbtc', 'solvbtc', 'susde', 'jitosol', 'bnsol', 'meth', 'ezeth', 'rseth', 'xaut', 'paxg'}


def fetch(url, binary=False, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
    return b if binary else b.decode('utf-8', 'replace')


def jget(url):
    return json.loads(fetch(url))


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


# ---------- 개별 출처 ----------

def src_global():
    g = jget('https://api.coingecko.com/api/v3/global')['data']
    return {'totalMcapUsd': g['total_market_cap']['usd'], 'totalMcapKrw': g['total_market_cap'].get('krw'),
            'mcapChange24h': g['market_cap_change_percentage_24h_usd'],
            'btcDominance': g['market_cap_percentage']['btc'], 'ethDominance': g['market_cap_percentage']['eth'],
            'activeCoins': g.get('active_cryptocurrencies')}


def src_top():
    rows = jget('https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=200&page=1'
                '&price_change_percentage=24h,7d,30d')
    return [{'rank': r['market_cap_rank'], 'id': r['id'], 'sym': r['symbol'].upper(), 'name': r['name'], 'img': r.get('image'),
             'price': r['current_price'], 'mcap': r['market_cap'], 'vol': r.get('total_volume'),
             'c24': r.get('price_change_percentage_24h_in_currency'), 'c7': r.get('price_change_percentage_7d_in_currency'),
             'c30': r.get('price_change_percentage_30d_in_currency')} for r in rows]


def src_mine():
    out = {}
    for cur in ('usd', 'krw'):
        rows = jget('https://api.coingecko.com/api/v3/coins/markets?vs_currency=%s&ids=bitcoin,ethereum,kaia'
                    '&price_change_percentage=24h,7d,30d' % cur)
        for r in rows:
            o = out.setdefault(r['id'], {'sym': r['symbol'].upper(), 'name': r['name'], 'rank': r['market_cap_rank'], 'img': r.get('image')})
            o['price_' + cur] = r['current_price']
            o['mcap_' + cur] = r['market_cap']
            o['c24'] = r.get('price_change_percentage_24h_in_currency')
            o['c7'] = r.get('price_change_percentage_7d_in_currency')
            o['c30'] = r.get('price_change_percentage_30d_in_currency')
            o['ath_' + cur] = r.get('ath')
            o['athChange'] = r.get('ath_change_percentage')
    return out


def src_fng():
    d = jget('https://api.alternative.me/fng/?limit=60')['data']
    return [{'v': int(x['value']), 'label': x['value_classification'], 't': int(x['timestamp'])} for x in d]


def src_upbit():
    rows = jget('https://api.upbit.com/v1/ticker?markets=KRW-BTC,KRW-ETH,KRW-USDT')
    out = {r['market'].split('-')[1]: {'price': r['trade_price'], 'c24': r['signed_change_rate'] * 100} for r in rows}
    try:
        r = jget('https://api.upbit.com/v1/ticker?markets=KRW-KAIA')[0]
        out['KAIA'] = {'price': r['trade_price'], 'c24': r['signed_change_rate'] * 100}
    except Exception:
        pass
    return out


def src_usd_prices():
    out = {}
    for sym in ('BTC', 'ETH'):
        try:
            out[sym] = float(jget(f'https://api.exchange.coinbase.com/products/{sym}-USD/ticker')['price'])
        except Exception:
            pair = {'BTC': 'XXBTZUSD', 'ETH': 'XETHZUSD'}[sym]
            out[sym] = float(jget(f'https://api.kraken.com/0/public/Ticker?pair={pair}')['result'][pair]['c'][0])
    return out


def src_fx():
    try:
        d = jget('https://query1.finance.yahoo.com/v8/finance/chart/KRW=X?interval=1m&range=1d')['chart']['result'][0]['meta']
        return {'usdkrw': d['regularMarketPrice'], 'src': '야후 파이낸스 실시간'}
    except Exception:
        pass
    try:
        d = jget('https://quotation-api-cdn.dunamu.com/v1/forex/recent?codes=FRX.KRWUSD')[0]
        return {'usdkrw': d['basePrice'], 'src': '하나은행 고시(두나무)'}
    except Exception:
        d = jget('https://open.er-api.com/v6/latest/USD')
        return {'usdkrw': d['rates']['KRW'], 'src': 'open.er-api'}


def num(s):
    s = s.strip().replace(',', '')
    if s in ('', '-', '0.0', '0'):
        return 0.0 if s in ('0.0', '0') else None
    neg = s.startswith('(') and s.endswith(')')
    s = s.strip('()')
    try:
        return -float(s) if neg else float(s)
    except ValueError:
        return None


ETF_SHOW = ('IBIT', 'FBTC', 'GBTC', 'ARKB', 'BITB', 'BTC')  # 대시보드에 표로 보여 주는 종목
ETF_DATE_FMTS = ('%d %b %Y', '%d %B %Y', '%b %d %Y', '%b %d, %Y', '%d %B, %Y', '%Y-%m-%d')


def _cells(row_html):
    """<tr> 한 줄에서 <td>/<th> 글자만 뽑는다. 유니코드 마이너스(\u2212)는 '-'로 통일."""
    out = []
    for c in re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', row_html, re.S):
        t = re.sub(r'<[^>]+>', '', c).replace('&nbsp;', ' ').replace('\u2212', '-').strip()
        out.append(re.sub(r'\s+', ' ', t))
    return out


def _etf_date(s):
    """표 첫 칸이 날짜면 date로. 날짜가 아니면(머리글·Fee·Total 요약 줄) None."""
    for f in ETF_DATE_FMTS:
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


def src_etf():
    """Farside 비트코인 현물 ETF 일별 순유입 표를 읽는다.

    표 구조(2026-12 기준): 1행 로고 + 마지막 칸 'Total' / 2행 티커 이름(마지막 칸 빈칸) / 3행 Fee / 이후 날짜별 행.
    예전에는 합계를 '마지막 칸'으로, 종목을 '티커 머리글과 순서대로 zip'으로 읽어서
    ① 열이 하나 늘거나 빈칸이 끼면 합계가 통째로 None이 되고(2026-12-08 실패 원인)
    ② 머리글과 값의 칸 수가 어긋나면 엉뚱한 종목에 값이 붙었다.
    지금은 머리글에서 'Total' 칸 번호를 찾아 쓰고, 티커도 같은 칸 번호로 맞춘다.
    """
    html = None
    for attempt in range(2):  # 응답이 잘리거나 일시적으로 다른 페이지가 오면 한 번 더
        try:
            html = fetch('https://farside.co.uk/btc/')
        except Exception:
            if attempt:
                raise
            time.sleep(3)
            continue
        head = total_col = None
        out, skipped = {}, {}
        for r in re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S):
            cells = _cells(r)
            if not cells:
                continue
            keys = [re.sub(r'\s+', '', c).upper() for c in cells]
            if head is None and 'IBIT' in keys:
                head = keys
                if total_col is None and 'TOTAL' in keys:
                    total_col = keys.index('TOTAL')
                continue
            if total_col is None and 'TOTAL' in keys and _etf_date(cells[0]) is None:
                total_col = keys.index('TOTAL')
                continue
            if head is None:
                continue
            d = _etf_date(cells[0])
            if d is None:
                continue
            if len(cells) < len(head):  # 칸이 모자란 행(발행 중이거나 잘린 행)은 버린다
                skipped[d.isoformat()] = f'{len(cells)}칸 (머리글 {len(head)}칸)'
                continue
            vals = {k: num(cells[i]) for i, k in enumerate(head) if k}
            tcol = total_col if total_col is not None else len(cells) - 1  # 합계 머리글이 사라진 페이지를 위한 예전 방식
            total = num(cells[tcol])
            nums = [num(c) for i, c in enumerate(cells) if i not in (0, tcol)]
            if total is not None and abs(sum(v for v in nums if v is not None) - total) > max(1.5, abs(total) * 0.002):
                # 종목 칸 합과 합계가 안 맞으면 열이 어긋난 행이므로 합계를 믿지 않는다
                skipped[d.isoformat()] = f'칸 합 불일치 (total={total})'
                total = None
            rec = {'date': d.isoformat(), 'total': total, **{t: vals.get(t) for t in ETF_SHOW}}
            old = out.get(rec['date'])  # 같은 날짜가 두 번 나오면 합계가 있는 행을 남긴다
            if old is None or (old['total'] is None and rec['total'] is not None):
                out[rec['date']] = rec
        done = [o for o in sorted(out.values(), key=lambda o: o['date']) if o['total'] is not None]
        if len(done) >= 3:
            break
        if attempt == 0:
            time.sleep(3)
    debug_path = os.path.join(DATA_DIR, 'debug_etf.txt')
    if len(done) < 3:
        i = (html or '').find('IBIT')
        open(debug_path, 'w').write(f'head={head}\ntotal_col={total_col} rows={len(out)} skipped={skipped} sample={list(out.values())[-2:]}\n---\n'
                                    + (html or '')[max(0, i - 3000):i + 6000])
        raise RuntimeError(f'farside parse failed: head={head and head[:4]}... total_col={total_col} rows={len(out)} skipped={skipped}')
    if os.path.exists(debug_path):
        os.remove(debug_path)  # 지난 실패 흔적을 data 브랜치에 계속 실어 보내지 않게
    newest = dt.date.fromisoformat(done[-1]['date'])
    if (dt.date.today() - newest).days > 8:
        raise RuntimeError(f'farside rows are stale: newest={done[-1]["date"]}')
    return {'unit': 'US$m', 'rows': done[-25:]}


def src_monthly(prev):
    """비트스탬프 일봉으로 월말 종가 -> 월간 수익률. 하루 한 번만 갱신."""
    if prev and prev.get('updated', '')[:10] == now_iso()[:10]:
        return prev
    closes = {}
    start = int(dt.datetime(2011, 9, 1, tzinfo=dt.timezone.utc).timestamp())
    while True:
        d = jget(f'https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=86400&limit=1000&start={start}')['data']['ohlc']
        if not d:
            break
        for c in d:
            t = dt.datetime.fromtimestamp(int(c['timestamp']), dt.timezone.utc)
            closes[(t.year, t.month)] = float(c['close'])  # 같은 달의 마지막 날 값으로 덮어쓰기
        last = int(d[-1]['timestamp'])
        if last <= start or len(d) < 1000:
            break
        start = last + 86400
        time.sleep(1)
    keys = sorted(closes)
    table = {}
    for i in range(1, len(keys)):
        y, m = keys[i]
        table.setdefault(str(y), {})[str(m)] = round((closes[keys[i]] / closes[keys[i - 1]] - 1) * 100, 2)
    return {'updated': now_iso(), 'table': table, 'note': '비트스탬프 BTC/USD 일봉의 월말 종가 기준(진행 중인 달은 오늘 종가까지)',
            'closes': {f'{y}-{m:02d}': closes[(y, m)] for y, m in keys}}


def src_m2(prev):
    """미국 M2(FRED M2SL, 십억 달러). 글로벌 M2 아님 — 대시보드에 명시."""
    if prev and prev.get('updated', '')[:10] == now_iso()[:10]:
        return prev
    csv = fetch('https://fred.stlouisfed.org/graph/fredgraph.csv?id=M2SL')
    pts = []
    for line in csv.strip().splitlines()[1:]:
        d, v = line.split(',')
        if v not in ('.', '') and d >= '2013-01-01':
            pts.append([d[:7], float(v)])
    return {'updated': now_iso(), 'series': 'US M2 (FRED M2SL, SA, $bn)', 'points': pts}


def altseason(top):
    """자체 계산 근사치: 스테이블·래핑 제외 상위 50개 중 30일 수익률이 BTC보다 높은 비율."""
    btc = next(r for r in top if r['id'] == 'bitcoin')['c30']
    def pegged(r):  # 스테이블코인·금·RWA처럼 가격이 고정된 자산 제외
        sym = r['sym'].lower()
        return (sym in STABLES or r['id'] in STABLES or 'usd' in sym or 'eur' in sym or
                (abs(r.get('c24') or 0) < 0.5 and abs(r.get('c7') or 0) < 1.5 and abs(r.get('c30') or 0) < 4))
    alts = [r for r in top if r['id'] != 'bitcoin' and not pegged(r) and r['c30'] is not None][:50]
    beat = sum(1 for r in alts if r['c30'] > btc)
    return {'value': round(beat / len(alts) * 100), 'n': len(alts), 'basis': '30일', 'btc30': btc}


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    prev = json.load(open(OUT)) if os.path.exists(OUT) else {}
    out = {'updatedAt': now_iso(), 'errors': {}, 'sourcesAt': dict(prev.get('sourcesAt', {}))}
    jobs = [('global', src_global), ('top', src_top), ('mine', src_mine), ('fng', src_fng), ('upbit', src_upbit),
            ('usd', src_usd_prices), ('fx', src_fx), ('etf', src_etf),
            ('monthly', lambda: src_monthly(prev.get('monthly'))), ('m2', lambda: src_m2(prev.get('m2')))]
    for name, fn in jobs:
        try:
            out[name] = fn()
            out['sourcesAt'][name] = now_iso()
        except Exception as e:
            out['errors'][name] = f'{type(e).__name__}: {e}'[:300]
            if name in prev:
                out[name] = prev[name]
        time.sleep(1.5)  # 코인게코 무료 한도 배려
    try:
        out['altseason'] = altseason(out['top'])
    except Exception as e:
        out['errors']['altseason'] = str(e)[:200]
    try:
        k = {}
        for sym in ('BTC', 'ETH'):
            k[sym] = round((out['upbit'][sym]['price'] / (out['usd'][sym] * out['fx']['usdkrw']) - 1) * 100, 2)
        k['USDT'] = round((out['upbit']['USDT']['price'] / out['fx']['usdkrw'] - 1) * 100, 2)
        out['kimchi'] = k
    except Exception as e:
        out['errors']['kimchi'] = str(e)[:200]
    json.dump(out, open(OUT, 'w'), ensure_ascii=False, separators=(',', ':'))
    print('ok:', [n for n, _ in jobs if n not in out['errors']], 'errors:', out['errors'])


if __name__ == '__main__':
    main()

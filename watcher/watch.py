"""사토시(Patoshi) 추정 코인 이동 감시기.

새 블록을 원본(raw) 그대로 받아 모든 거래의 입력(input)을 직접 파싱하고,
입력이 가리키는 이전 거래(prev txid)가 Patoshi 블록의 코인베이스 거래면 '이동'으로 판정한다.
P2PK 지출은 입력에 공개키가 없으므로 주소가 아니라 코인베이스 txid로 대조해야 정확하다.

상태: data/watch_state.json (마지막 확인 블록, 이벤트 누적)
알림: NTFY_TOPIC 환경변수가 있으면 ntfy.sh로 긴급 푸시, GITHUB_OUTPUT에 moved 개수 기록
"""
import calendar, hashlib, io, json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(HERE, '..', 'data'))
STATE = os.path.join(DATA_DIR, 'watch_state.json')
APIS = ['https://mempool.space/api', 'https://blockstream.info/api']
MAX_BLOCKS_PER_RUN = int(os.environ.get('MAX_BLOCKS', '60'))
UA = {'User-Agent': 'dy-crypto-desk-watcher/1.0'}


def get(path, binary=False):
    last = None
    for base in APIS:
        for attempt in range(3):
            try:
                req = urllib.request.Request(base + path, headers=UA)
                with urllib.request.urlopen(req, timeout=60) as r:
                    b = r.read()
                    return b if binary else b.decode()
            except Exception as e:  # 다음 시도 / 다음 출처
                last = e
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f'all sources failed for {path}: {last}')


def dsha(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def varint(s):
    n = s.read(1)[0]
    if n < 0xfd:
        return n
    return int.from_bytes(s.read({0xfd: 2, 0xfe: 4, 0xff: 8}[n]), 'little')


def parse_block(raw):
    """raw 블록 -> [(txid, [(prev_txid, vout), ...], [(value_sats, scriptPubKey_hex), ...])]"""
    s = io.BytesIO(raw)
    header = s.read(80)
    txs = []
    for _ in range(varint(s)):
        start = s.tell()
        version = s.read(4)
        segwit = False
        marker = s.read(2)
        if marker == b'\x00\x01':
            segwit = True
        else:
            s.seek(-2, 1)
        body_start = s.tell()
        ins = []
        for _ in range(varint(s)):
            prev = s.read(32)[::-1].hex()
            vout = int.from_bytes(s.read(4), 'little')
            s.read(varint(s))  # scriptSig
            s.read(4)          # sequence
            ins.append((prev, vout))
        outs = []
        for _ in range(varint(s)):
            val = int.from_bytes(s.read(8), 'little')
            spk = s.read(varint(s)).hex()
            outs.append((val, spk))
        body_end = s.tell()
        if segwit:
            for _ in range(len(ins)):
                for _ in range(varint(s)):
                    s.read(varint(s))
        lock = s.read(4)
        if segwit:
            end = s.tell()
            s.seek(body_start)
            body = s.read(body_end - body_start)
            s.seek(end)
            txid = dsha(version + body + lock)[::-1].hex()
        else:
            end = s.tell()
            s.seek(start)
            txid = dsha(s.read(end - start))[::-1].hex()
        txs.append((txid, ins, outs))
    if s.read(1):
        raise ValueError('trailing bytes after block')
    return header, txs


def merkle_root(txids):
    layer = [bytes.fromhex(t)[::-1] for t in txids]
    while len(layer) > 1:
        if len(layer) % 2:
            layer.append(layer[-1])
        layer = [dsha(layer[i] + layer[i + 1]) for i in range(0, len(layer), 2)]
    return layer[0][::-1].hex()


def check_block(raw, expect_hash):
    header, txs = parse_block(raw)
    if dsha(header)[::-1].hex() != expect_hash:
        raise ValueError('header hash mismatch')
    if merkle_root([t[0] for t in txs]) != header[36:68][::-1].hex():
        raise ValueError('merkle root mismatch (parse error)')
    return txs


def notify(title, body, priority='urgent', tags='rotating_light'):
    topic = os.environ.get('NTFY_TOPIC', '').strip()
    if not topic:
        return
    # 헤더는 latin-1만 허용되므로 한글 제목은 JSON 게시 방식으로 보낸다
    payload = json.dumps({'topic': topic, 'title': title, 'message': body, 'priority': 5 if priority == 'urgent' else 3,
                          'tags': tags.split(',')}).encode()
    req = urllib.request.Request('https://ntfy.sh/', data=payload, method='POST',
                                 headers={'Content-Type': 'application/json', **UA})
    try:
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:
        print('ntfy failed:', e)


PATTERN_WINDOW = int(os.environ.get('PATTERN_WINDOW', '6'))   # 블록 수(약 1시간)
PATTERN_TXS = int(os.environ.get('PATTERN_TXS', '3'))         # 이 안에 서로 다른 거래 몇 건이면 '탈취 패턴'
FOLLOWUPS_H = (1, 6, 24)
BIPS = {'360': 'https://raw.githubusercontent.com/bitcoin/bips/master/bip-0360.mediawiki',
        '361': 'https://raw.githubusercontent.com/bitcoin/bips/master/bip-0361.mediawiki'}
CHECKLIST = ("판단 체크리스트\n① 서로 무관한 옛 지갑 여러 개가 동시에 움직였나?\n② 거래소·브리지로 들어갔나, 새 주소에 보관 중인가?\n"
             "③ 일반 거래가 가로채졌다는 보고가 있나?\n→ 탈취 확인 시 트리거 A: 절반 매도 (확인 전엔 보류)")
ISO = lambda t=None: time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def jget(path):
    return json.loads(get(path))


def load_sets():
    pat = json.load(open(os.path.join(HERE, 'patoshi_watch.json')))
    early_path = os.path.join(HERE, 'early_p2pk.json')
    early = json.load(open(early_path)) if os.path.exists(early_path) else {'meta': {}, 'watch': {}}
    return pat, early


def bip_check(st):
    """BIP-360/361 문서의 Status 줄이 바뀌면 알림. 첫 실행은 기준값만 저장."""
    cur = st.setdefault('bips', {})
    changes = []
    for n, url in BIPS.items():
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                text = r.read().decode('utf-8', 'replace')
        except Exception as e:
            print('bip fetch failed', n, e)
            continue
        status = title = None
        for line in text.splitlines():
            l = line.strip()
            if l.lower().startswith('status:') and status is None:
                status = l.split(':', 1)[1].strip()
            if l.lower().startswith('title:') and title is None:
                title = l.split(':', 1)[1].strip()
        if not status:
            continue
        old = cur.get(n, {}).get('status')
        if old and old != status:
            changes.append((n, title, old, status))
        cur[n] = {'status': status, 'title': title, 'checkedAt': ISO()}
    return changes


def describe_output(txid, i):
    """출력 i가 이후 어디로 갔는지 한 줄 요약 (대형 주소면 거래소 등 서비스로 추정)."""
    o = jget(f'/tx/{txid}/outspend/{i}')
    if not o.get('spent'):
        return 'unspent', None
    nxt = jget(f"/tx/{o['txid']}")
    big = []
    for vo in nxt.get('vout', [])[:5]:
        a = vo.get('scriptpubkey_address')
        if not a:
            continue
        try:
            n = jget(f'/address/{a}')['chain_stats']['tx_count']
            if n >= 5000:
                big.append(a)
        except Exception:
            pass
    return ('to_service' if big else 'moved'), o['txid']


def followup(ev):
    res = {'unspent': 0, 'moved': 0, 'to_service': 0}
    for i, _ in enumerate(ev.get('outputs', [])[:10]):
        try:
            k, _ = describe_output(ev['txid'], i)
            res[k] += 1
        except Exception as e:
            print('followup err', e)
    return res


def main():
    pat, early = load_sets()
    meta, wset, eset = pat['meta'], pat['watch'], early['watch']
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(STATE):
        st = json.load(open(STATE))
    else:
        st = {'checkedHeight': meta['baselineHeight'], 'checkedHash': meta['baselineHash'], 'events': []}
    st.setdefault('events', [])
    spent = {i.get('outpoint') or (i.get('coinbaseTxid', '') + ':0') for e in st['events'] for i in e['inputs']}
    tip = int(get('/blocks/tip/height'))
    moved = []
    h = st['checkedHeight']
    if get(f'/block-height/{h}').strip() != st['checkedHash']:
        h = max(meta['baselineHeight'], h - 6)
        print('reorg detected, rescanning from', h)
    end = min(tip, h + MAX_BLOCKS_PER_RUN)
    for height in range(h + 1, end + 1):
        bh = get(f'/block-height/{height}').strip()
        txs = check_block(get(f'/block/{bh}/raw', binary=True), bh)
        for txid, ins, outs in txs:
            hits = []
            for p, v in ins:
                op = f'{p}:{v}'
                if op in spent:
                    continue
                if v == 0 and p in wset:
                    hits.append({'outpoint': op, 'coinbaseTxid': p, 'kind': 'patoshi', 'patoshiHeight': wset[p][0],
                                 'confidence': {'h': 'high', 'm': 'medium'}[wset[p][1]], 'btc': wset[p][2]})
                elif op in eset:
                    hits.append({'outpoint': op, 'kind': 'early', 'originHeight': eset[op][0], 'btc': eset[op][1]})
            if not hits:
                continue
            kind = 'patoshi' if any(x['kind'] == 'patoshi' for x in hits) else 'early'
            ev = {'txid': txid, 'height': height, 'blockHash': bh, 'detectedAt': ISO(), 'kind': kind,
                  'btc': round(sum(x['btc'] for x in hits), 8), 'inputs': hits,
                  'outputs': [{'btc': v / 1e8, 'script': spk[:80]} for v, spk in outs[:10]],
                  'followups': {str(k): None for k in FOLLOWUPS_H}}
            st['events'].append(ev)
            spent.update(x['outpoint'] for x in hits)
            moved.append(ev)
        st['checkedHeight'], st['checkedHash'] = height, bh
        print('checked', height, len(txs), 'txs')

    # 탈취 패턴: 최근 PATTERN_WINDOW 블록 안에 서로 다른 거래 PATTERN_TXS건 이상이 옛 지갑을 썼는가
    recent = [e for e in st['events'] if e['height'] > st['checkedHeight'] - PATTERN_WINDOW]
    pattern = len({e['txid'] for e in recent}) >= PATTERN_TXS and any(e in moved for e in recent)
    if pattern:
        st.setdefault('patternAlerts', []).append({'at': ISO(), 'height': st['checkedHeight'], 'txs': [e['txid'] for e in recent],
                                                   'btc': round(sum(e['btc'] for e in recent), 8)})

    # 이동 후 1·6·24시간 추적
    due = []
    now = time.time()
    for e in st['events']:
        t0 = calendar.timegm(time.strptime(e['detectedAt'], '%Y-%m-%dT%H:%M:%SZ'))
        for k in list((e.get('followups') or {}).keys()):
            if e['followups'][k] is None and now - t0 >= int(k) * 3600:
                e['followups'][k] = {'at': ISO(), **followup(e)}
                due.append((e, k))

    bip_changes = bip_check(st)

    st['tip'] = tip
    st['checkedAt'] = ISO()
    st['watchedBlocks'] = meta['unspent_blocks']
    st['watchedBtc'] = round(meta['unspent_btc'] - sum(i['btc'] for e in st['events'] for i in e['inputs'] if i.get('kind', 'patoshi') == 'patoshi'), 8)
    st['highConfidenceBtc'] = meta['high_unspent_btc']
    st['earlyWatched'] = early.get('meta', {}).get('outputs', len(eset))
    st['earlyRange'] = early.get('meta', {}).get('range')
    st['source'] = meta['source']
    json.dump(st, open(STATE, 'w'), ensure_ascii=False, indent=1)

    link = lambda tx: f'https://mempool.space/tx/{tx}'
    if pattern:
        notify('🚨 탈취 패턴 의심: 옛 지갑 동시 이동',
               f"최근 {PATTERN_WINDOW}블록 안에 서로 다른 거래 {len({e['txid'] for e in recent})}건이 초기 지갑 코인 "
               f"{sum(e['btc'] for e in recent):,.2f} BTC를 움직였습니다.\n\n{CHECKLIST}")
    for ev in moved:
        if ev['kind'] == 'patoshi':
            notify('사토시 추정 코인 이동 감지',
                   f"{ev['btc']:,.2f} BTC · 블록 #{ev['height']:,}\nPatoshi 블록 "
                   f"{', '.join([str(i['patoshiHeight']) for i in ev['inputs'] if i['kind'] == 'patoshi'][:5])}\n{link(ev['txid'])}\n\n{CHECKLIST}")
        else:
            notify('초기 채굴자 지갑 이동', f"{ev['btc']:,.2f} BTC · 블록 #{ev['height']:,} · {len(ev['inputs'])}개 출력 "
                   f"(최초 블록 {min(i['originHeight'] for i in ev['inputs'])})\n해마다 몇 번씩 있는 일입니다. 동시 다발이면 별도 긴급 알림이 갑니다.\n{link(ev['txid'])}",
                   priority='default', tags='eyes')
    for ev, k in due:
        f = ev['followups'][k]
        notify(f'이동 {k}시간 후 추적', f"{ev['btc']:,.2f} BTC (블록 #{ev['height']:,})\n그대로 보관 {f['unspent']} · 다시 이동 {f['moved']} · "
               f"대형 서비스(거래소 추정)로 {f['to_service']}\n{link(ev['txid'])}", priority='urgent' if f['to_service'] else 'default', tags='mag')
    for n, title, old, new in bip_changes:
        notify(f'BIP-{n} 상태 변경: {old} → {new}', f"{title}\n양자 대응 업그레이드 진행 신호입니다.\nhttps://github.com/bitcoin/bips/blob/master/bip-0{n}.mediawiki",
               priority='default', tags='scroll')
    if os.environ.get('TEST_PUSH') == 'true':
        notify('크립토 데스크 알림 테스트', f"감시기 정상 작동 · 확인 블록 #{st['checkedHeight']:,} · 감시 물량 {st['watchedBtc']:,.0f} BTC", priority='default', tags='white_check_mark')
    out = os.environ.get('GITHUB_OUTPUT')
    pmoved = [e for e in moved if e['kind'] == 'patoshi']
    if out and (pmoved or pattern):
        with open(out, 'a') as fh:
            fh.write(f'moved={len(pmoved) + (1 if pattern else 0)}\n')
    print(json.dumps({k: st[k] for k in ('checkedHeight', 'tip', 'watchedBtc')}), 'new events:', len(moved), 'pattern:', pattern,
          'followups:', len(due), 'bips:', st.get('bips'))


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'selftest':
        import gzip
        fx = sys.argv[2]
        meta = json.load(open(os.path.join(fx, 'recent-block.meta.json')))
        raw = bytes.fromhex(gzip.open(os.path.join(fx, 'recent-block.hex.gz')).read().decode().strip())
        txs = check_block(raw, meta['hash'])
        assert len(txs) == meta['n_tx'] and txs[1][0] == meta['second_txid'] and txs[-1][0] == meta['last_txid']
        b170 = bytes.fromhex(open(os.path.join(fx, 'block170.hex')).read().strip())
        _, t170 = parse_block(b170)
        assert t170[1][1][0][0] == '0437cd7f8525ceed2324359c2d0ba26006d92d856a9c20fa0241106ee5a597c9'
        w = json.load(open(os.path.join(HERE, 'patoshi_watch.json')))['watch']
        print('selftest ok:', len(txs), 'txs, merkle ok; block170 spends block9 coinbase; block9 in watchset (already spent, expect False):', '0437cd7f8525ceed2324359c2d0ba26006d92d856a9c20fa0241106ee5a597c9' in w)
    else:
        main()

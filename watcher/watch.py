"""사토시(Patoshi) 추정 코인 이동 감시기.

새 블록을 원본(raw) 그대로 받아 모든 거래의 입력(input)을 직접 파싱하고,
입력이 가리키는 이전 거래(prev txid)가 Patoshi 블록의 코인베이스 거래면 '이동'으로 판정한다.
P2PK 지출은 입력에 공개키가 없으므로 주소가 아니라 코인베이스 txid로 대조해야 정확하다.

상태: data/watch_state.json (마지막 확인 블록, 이벤트 누적)
알림: NTFY_TOPIC 환경변수가 있으면 ntfy.sh로 긴급 푸시, GITHUB_OUTPUT에 moved 개수 기록
"""
import hashlib, io, json, os, sys, time, urllib.request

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


def main():
    watch = json.load(open(os.path.join(HERE, 'patoshi_watch.json')))
    meta, wset = watch['meta'], watch['watch']
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(STATE):
        st = json.load(open(STATE))
    else:
        st = {'checkedHeight': meta['baselineHeight'], 'checkedHash': meta['baselineHash'], 'events': []}
    spent = {e['txid'] for e in st['events']}
    tip = int(get('/blocks/tip/height'))
    moved = []
    h = st['checkedHeight']
    # 재구성(reorg) 확인: 마지막 확인 블록 해시가 바뀌었으면 6블록 되돌아가 다시 검사
    if get(f'/block-height/{h}').strip() != st['checkedHash']:
        h = max(meta['baselineHeight'], h - 6)
        print('reorg detected, rescanning from', h)
    end = min(tip, h + MAX_BLOCKS_PER_RUN)
    for height in range(h + 1, end + 1):
        bh = get(f'/block-height/{height}').strip()
        txs = check_block(get(f'/block/{bh}/raw', binary=True), bh)
        for txid, ins, outs in txs:
            hits = [(p, v) for p, v in ins if p in wset and v == 0 and p not in spent]
            if not hits:
                continue
            btc = sum(wset[p][2] for p, _ in hits)
            ev = {'txid': txid, 'height': height, 'blockHash': bh, 'detectedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                  'btc': round(btc, 8), 'inputs': [{'coinbaseTxid': p, 'patoshiHeight': wset[p][0], 'confidence': {'h': 'high', 'm': 'medium'}[wset[p][1]], 'btc': wset[p][2]} for p, _ in hits],
                  'outputs': [{'btc': v / 1e8, 'script': spk[:80]} for v, spk in outs[:10]]}
            st['events'].append(ev)
            spent.update(p for p, _ in hits)
            moved.append(ev)
        st['checkedHeight'], st['checkedHash'] = height, bh
        print('checked', height, len(txs), 'txs')
    st['tip'] = tip
    st['checkedAt'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    st['watchedBlocks'] = meta['unspent_blocks']
    st['watchedBtc'] = round(meta['unspent_btc'] - sum(e['btc'] for e in st['events']), 8)
    st['highConfidenceBtc'] = meta['high_unspent_btc']
    st['source'] = meta['source']
    json.dump(st, open(STATE, 'w'), ensure_ascii=False, indent=1)
    for ev in moved:
        notify('사토시 추정 코인 이동 감지',
               f"{ev['btc']:,.2f} BTC · 블록 #{ev['height']:,}\nPatoshi 블록 {', '.join(str(i['patoshiHeight']) for i in ev['inputs'][:5])}\nhttps://mempool.space/tx/{ev['txid']}")
    if os.environ.get('TEST_PUSH') == 'true':
        notify('크립토 데스크 알림 테스트', f"감시기 정상 작동 · 확인 블록 #{st['checkedHeight']:,} · 감시 물량 {st['watchedBtc']:,.0f} BTC", priority='default', tags='white_check_mark')
    out = os.environ.get('GITHUB_OUTPUT')
    if out and moved:
        with open(out, 'a') as f:
            f.write(f'moved={len(moved)}\n')
    print(json.dumps({k: st[k] for k in ('checkedHeight', 'tip', 'watchedBtc')}), 'new events:', len(moved))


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

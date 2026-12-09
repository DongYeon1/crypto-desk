"""감시 목록 독립 검증 (수동 실행, 약 1시간).

외부 데이터셋의 '미이동' 판정을 그대로 믿지 않고, Patoshi로 지정된 모든 코인베이스 출력
(감시 목록 + 데이터셋이 '이미 이동'으로 본 것 포함)의 현재 상태를 mempool.space/blockstream에
하나씩 직접 물어본다. 결과는 watcher/verify_report.json 으로 저장한다.

- 감시 목록에 있는데 실제로는 이미 쓰인 코인 -> 목록에서 빼야 함 (오탐 방지)
- 감시 목록에 없는데 실제로는 아직 안 쓰인 코인 -> 목록에 넣어야 함 (누락 방지, 가장 중요)
"""
import csv, json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
APIS = ['https://mempool.space/api', 'https://blockstream.info/api']
UA = {'User-Agent': 'dy-crypto-desk-verify/1.0'}


def outspend(txid):
    last = None
    for attempt in range(6):
        base = APIS[attempt % 2]
        try:
            with urllib.request.urlopen(urllib.request.Request(f'{base}/tx/{txid}/outspend/0', headers=UA), timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f'{txid}: {last}')


def main(csv_path):
    rows = [r for r in csv.DictReader(open(csv_path)) if r['attributed'] == 'true']
    watch = json.load(open(os.path.join(HERE, 'patoshi_watch.json')))['watch']
    missing, stale, errors, checked = [], [], [], 0
    for i, r in enumerate(rows):
        txid = r['coinbase_txid']
        try:
            st = outspend(txid)
        except Exception as e:
            errors.append(str(e)[:200])
            continue
        checked += 1
        spent = bool(st.get('spent'))
        if not spent and txid not in watch:
            missing.append({'txid': txid, 'height': int(r['height']), 'btc': float(r['value_btc'])})
        if spent and txid in watch:
            stale.append({'txid': txid, 'height': int(r['height']), 'spentIn': st.get('txid'), 'spentHeight': (st.get('status') or {}).get('block_height')})
        if i % 500 == 0:
            print(f'{i}/{len(rows)} missing={len(missing)} stale={len(stale)} errors={len(errors)}', flush=True)
        time.sleep(0.12)
    rep = {'checkedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'attributed': len(rows), 'checked': checked,
           'watchList': len(watch), 'missingFromWatch': missing, 'spentButWatched': stale, 'errors': errors[:50], 'errorCount': len(errors),
           'ok': not missing and not stale and not errors}
    json.dump(rep, open(os.path.join(HERE, 'verify_report.json'), 'w'), indent=1)
    print(json.dumps({k: v if not isinstance(v, list) else len(v) for k, v in rep.items()}))
    # 누락분이 있으면 감시 목록에 바로 추가 (누락 방지가 최우선)
    if missing:
        for m in missing:
            watch[m['txid']] = [m['height'], 'm', m['btc']]
        w = json.load(open(os.path.join(HERE, 'patoshi_watch.json')))
        w['watch'] = watch
        w['meta']['unspent_blocks'] = len(watch)
        w['meta']['unspent_btc'] = round(sum(v[2] for v in watch.values()), 8)
        w['meta']['source'] += f" + verify {rep['checkedAt']} (+{len(missing)})"
        json.dump(w, open(os.path.join(HERE, 'patoshi_watch.json'), 'w'), separators=(',', ':'))


if __name__ == '__main__':
    main(sys.argv[1])

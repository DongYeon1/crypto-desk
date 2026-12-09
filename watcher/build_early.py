"""초기 채굴자 P2PK 감시 목록 만들기 (한 번만, 여러 실행에 나눠서 이어 달리기).

블록 1부터 END까지 원본 블록을 받아, 공개키가 그대로 드러난 P2PK 출력(양자에 구조적으로 노출)을
모두 모은다. Patoshi(사토시 추정) 코인베이스는 이미 따로 감시하므로 제외한다.
이미 쓰인 출력이 섞여 있어도 괜찮다 — 한 번 쓰인 출력은 다시 쓰일 수 없으므로 오탐이 생기지 않는다.

출력: watcher/early_p2pk.json  {"meta": {...}, "watch": {"txid:vout": [height, btc]}}
"""
import json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import watch as W  # noqa: E402  (같은 파서·API 재사용)

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'early_p2pk.json')
END = int(os.environ.get('EARLY_END', '120000'))
BUDGET_MIN = float(os.environ.get('BUDGET_MIN', '300'))


def is_p2pk(spk):
    return (len(spk) == 134 and spk.startswith('41') and spk.endswith('ac')) or \
           (len(spk) == 70 and spk.startswith('21') and spk.endswith('ac'))


def main():
    t_start = time.time()
    patoshi = set(json.load(open(os.path.join(HERE, 'patoshi_watch.json')))['watch'])
    import csv
    patoshi |= {r['coinbase_txid'] for r in csv.DictReader(open(os.path.join(HERE, 'patoshi-blocks.csv'))) if r['attributed'] == 'true'}
    d = json.load(open(OUT)) if os.path.exists(OUT) else {'meta': {'next': 1, 'end': END}, 'watch': {}}
    meta, wset = d['meta'], d['watch']
    h = meta['next']
    while h <= END and (time.time() - t_start) / 60 < BUDGET_MIN:
        blocks = W.jget(f'/blocks/{min(END, h + 14)}')  # 최대 15개(높이 내림차순)
        blocks = sorted([b for b in blocks if h <= b['height'] <= END], key=lambda b: b['height'])
        if not blocks:
            raise RuntimeError(f'no blocks returned at {h}')
        for b in blocks:
            txs = W.check_block(W.get(f"/block/{b['id']}/raw", binary=True), b['id'])
            for i, (txid, ins, outs) in enumerate(txs):
                for vout, (val, spk) in enumerate(outs):
                    if not is_p2pk(spk):
                        continue
                    if i == 0 and vout == 0 and txid in patoshi:
                        continue
                    wset[f'{txid}:{vout}'] = [b['height'], round(val / 1e8, 8)]
            h = b['height'] + 1
        if h % 2000 < 15:
            print(f'height {h} outputs {len(wset)} elapsed {(time.time() - t_start) / 60:.1f}m', flush=True)
            meta.update(next=h, outputs=len(wset))
            json.dump(d, open(OUT, 'w'), separators=(',', ':'))
    meta.update(next=h, outputs=len(wset), end=END, done=h > END, range=f'블록 1~{min(h - 1, END):,} P2PK (사토시 제외)',
                btcTotal=round(sum(v[1] for v in wset.values()), 2), updated=W.ISO())
    json.dump(d, open(OUT, 'w'), separators=(',', ':'))
    print(json.dumps(meta, ensure_ascii=False))
    gh = os.environ.get('GITHUB_OUTPUT')
    if gh:
        with open(gh, 'a') as f:
            f.write(f"done={'true' if meta['done'] else 'false'}\n")


if __name__ == '__main__':
    main()

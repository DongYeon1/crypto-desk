# crypto-desk

개인용 크립토 대시보드 (GitHub Pages) + 사토시(Patoshi 패턴) 추정 코인 이동 감시기 (GitHub Actions, 10분 간격).

- `index.html` — 대시보드. `data` 브랜치의 JSON을 읽고, 업비트 시세·최신 블록 높이는 브라우저에서 실시간 갱신
- `watcher/watch.py` — 새 블록 원본을 받아 모든 입력을 Patoshi 코인베이스 txid와 대조. 이동 시 ntfy 푸시 + 이슈 생성
- `watcher/patoshi_watch.json` — 감시 목록. 출처: [GPoet/patoshi-check](https://github.com/GPoet/patoshi-check) dataset v1 (attributed=true) 및 그 baseline(블록 978,894 기준 미이동분)
- `collector/collect.py` — 코인게코, alternative.me, 업비트, 코인베이스/크라켄, 환율, Farside, 비트스탬프, FRED 수집
- 비밀값: `NTFY_TOPIC` (Settings → Secrets and variables → Actions)

투자 조언 아님.

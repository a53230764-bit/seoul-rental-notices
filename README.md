# 서울 임대주택 공고판

서울 지역 행복주택, 매입임대, 청년안심주택(공공·민간), 공공지원 민간임대 모집공고를
매일 오전 6시(한국 시간)에 모아 GitHub Pages 사이트로 보여줍니다.

- `scraper/collect.py`: LH청약플러스, SH, 청년안심주택, 청약홈의 공개 공고 목록·상세를 읽어 `site/notices.json` 저장.
  요청 사이 2초씩 쉬고, 한 기관이 실패하면 그 기관은 이전 데이터를 유지합니다.
- `site/index.html`: 휴대폰용 공고판. 검색엔진 노출 차단(noindex) 설정.
- `.github/workflows/update.yml`: 매일 자동 실행 + 사이트 배포. Actions 탭에서 "Run workflow"로 바로 실행할 수도 있습니다.

정보는 요약이며, 신청 전 반드시 공고문 원문을 확인하세요.

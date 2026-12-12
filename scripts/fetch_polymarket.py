#!/usr/bin/env python3
"""Polymarket gamma API fetcher v4 — GitHub Actions 러너에서 실행.

v4 변경점 (2026-12-11)
- 확률을 `outcomePrices[0]`이 아니라 `outcomes`의 라벨로 찾는다.
  (스포츠/Over-Under 마켓은 첫 outcome이 Yes가 아니어서 이전 값이 오표시됐다)
- 결과 라벨·가격 배열(outcomes/prices)을 함께 저장해 UI가 실제 라벨로 그린다.
- 이벤트 API의 태그를 카테고리로 사용한다(마켓 API의 category는 전부 빈값).
- 소스가 모두 실패하거나 0건이면 data.json을 덮어쓰지 않고 exit 2 (스냅샷 보존).
- 재시도/지수 백오프, 원자적 파일 쓰기, KST 마감 시각(endKst) 추가.
- 기존 출력 스키마(question/slug/url/prob/vol24h/volTotal/liquidity/endDate/category)는 유지.

이 파일은 `.github/workflows/sync.yml`이 3시간 주기(`17 */3 * * *`, 큐 지연 가능)에 실행한다.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

UA = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) polymarket-lab/1.0",
    "Accept": "application/json",
}
KST = timezone(timedelta(hours=9))
EVENTS_URL = "https://gamma-api.polymarket.com/events"
MARKETS_URL = "https://gamma-api.polymarket.com/markets"
DEFAULT_LIMIT = 50
STALE_GRACE_HOURS = 24

# 이벤트 태그는 사이트 편집 태그라 노이즈가 많다. 대시보드 필터가 쓸 수 있게
# 넓은 버킷으로 정규화한다. 위에서부터 우선순위.
CATEGORY_RULES = (
    ("스포츠", ("sports", "esports", "games", "soccer", "football", "tennis", "nfl", "nba",
                "nhl", "mlb", "ufc", "boxing", "cricket", "golf", "formula 1", "f1", "cs2",
                "dota", "league of legends", "ucl", "uel", "premier league")),
    ("암호화폐", ("crypto", "bitcoin", "btc", "ethereum", "eth", "defi", "nft", "solana",
                  "xrp", "stablecoin", "airdrop")),
    ("경제", ("economy", "fed", "fomc", "fed rates", "interest rates", "inflation", "macro",
               "business", "stocks", "earnings", "tariff", "recession", "gdp", "jobs report")),
    ("정치", ("politics", "election", "elections", "primaries", "congress", "senate", "trump",
               "president", "government", "geopolitics", "impeach", "nominee", "supreme court")),
    ("세계", ("world", "middle east", "iran", "israel", "ukraine", "russia", "china", "europe",
               "france", "united states", "venezuela", "war", "ceasefire", "nato", "gaza")),
    ("테크", ("tech", "ai", "science", "space", "climate", "openai", "spacex", "apple", "nvidia")),
    ("문화", ("culture", "movies", "movie", "music", "entertainment", "awards", "oscars", "tv",
               "celebrity", "pop culture", "box office")),
)


def _tag_text(tags):
    labels = []
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict):
                label = (tag.get("label") or "").strip()
                if label:
                    labels.append(label)
    return labels


def categorize(tags):
    """이벤트 태그 → 대시보드 필터용 버킷. 못 맞추면 '기타'."""
    labels = _tag_text(tags)
    lowered = [label.lower() for label in labels]
    for bucket, words in CATEGORY_RULES:
        for word in words:
            pattern = re.compile(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])")
            if any(pattern.search(label) for label in lowered):
                return bucket
    return "기타"


class FetchError(RuntimeError):
    """데이터 소스를 가져오지 못했을 때."""


def _open(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_json(url, timeout=30, retries=3, backoff=2.0, sleep=time.sleep):
    """GET + JSON 파싱. 실패 시 재시도 후 FetchError."""
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with _open(req, timeout=timeout) as resp:
                raw = resp.read()
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 어떤 네트워크/파싱 오류든 재시도
            last = exc
            if attempt < retries - 1:
                sleep(backoff * (attempt + 1))
    raise FetchError("%s failed after %d attempts: %r" % (url, retries, last))


def fnum(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _json_list(value):
    """gamma API는 배열 필드를 JSON 문자열로도 준다."""
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def outcome_table(market):
    """[{label, prob}] — 라벨과 확률을 짝지어 돌려준다."""
    labels = [str(x) for x in _json_list(market.get("outcomes"))]
    prices = _json_list(market.get("outcomePrices"))
    table = []
    for i, label in enumerate(labels):
        price = prices[i] if i < len(prices) else None
        prob = round(fnum(price) * 100, 2) if price is not None else None
        table.append({"label": label, "prob": prob})
    return table


def primary_outcome(table):
    """대표 확률: Yes 라벨이 있으면 Yes, 없으면 첫 유효 outcome (v3의 [0]과 다름)."""
    for row in table:
        if row["label"].strip().lower() == "yes" and row["prob"] is not None:
            return row["label"], row["prob"]
    for row in table:
        if row["prob"] is not None:
            return row["label"], row["prob"]
    return None, None


def kst_text(iso):
    """UTC ISO 문자열 → 'YYYY-MM-DD HH:MM' (KST). 실패하면 None."""
    if not iso or not isinstance(iso, str):
        return None
    text = iso.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M")


def _tag_label(event):
    """이벤트 → 카테고리 버킷 (태그 정규화)."""
    if not isinstance(event, dict):
        return ""
    bucket = categorize(event.get("tags"))
    if bucket != "기타":
        return bucket
    category = (event.get("category") or "").strip()
    return category


def _end_dt(market):
    iso = market.get("endDate") or market.get("endDateIso")
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def build_row(market, event=None, now=None):
    """마켓 1건 → data.json 행. 스키마 키는 v3와 호환."""
    now = now or datetime.now(timezone.utc)
    table = outcome_table(market)
    label, prob = primary_outcome(table)
    end_dt = _end_dt(market)
    end_iso = market.get("endDate") or market.get("endDateIso")
    category = _tag_label(event) if event else ""
    if not category:
        market_tags = market.get("tags")
        if isinstance(market_tags, list) and market_tags:
            category = categorize(market_tags)
            if category == "기타" and isinstance(market_tags[0], dict):
                category = (market_tags[0].get("label") or "").strip()
    if not category:
        category = (market.get("category") or "").strip()
    slug = market.get("slug")
    return {
        "question": market.get("question") or market.get("title") or "?",
        "slug": slug,
        "url": "https://polymarket.com/market/" + str(slug or ""),
        "prob": prob,
        "probLabel": label,
        "outcomes": [row["label"] for row in table],
        "prices": [row["prob"] for row in table],
        "vol24h": round(fnum(market.get("volume24hr"))),
        "volTotal": round(fnum(market.get("volumeNum") or market.get("volume"))),
        "liquidity": round(fnum(market.get("liquidityNum") or market.get("liquidity"))),
        "endDate": end_iso,
        "endKst": kst_text(end_iso),
        "category": category or "기타",
        "event": (event or {}).get("title") if isinstance(event, dict) else None,
        "ended": bool(end_dt and end_dt < now),
    }


def _usable(market, now):
    """닫힘/보관/비활성, 그리고 오래 지난 마켓은 제외."""
    if not isinstance(market, dict):
        return False
    if market.get("closed") or market.get("archived"):
        return False
    if market.get("active") is False:
        return False
    if not (market.get("question") or market.get("title")):
        return False
    end_dt = _end_dt(market)
    if end_dt and end_dt < now - timedelta(hours=STALE_GRACE_HOURS):
        return False
    return True


def build_rows(events=None, markets=None, now=None, limit=DEFAULT_LIMIT, previous=None):
    """이벤트(권장) 또는 마켓 목록 → 24h 거래량 상위 limit 행 (+직전 대비 delta)."""
    now = now or datetime.now(timezone.utc)
    rows = []
    if events:
        for event in events:
            if not isinstance(event, dict):
                continue
            if event.get("closed"):
                continue
            for market in event.get("markets") or []:
                if _usable(market, now):
                    rows.append(build_row(market, event=event, now=now))
    if markets:
        for market in markets:
            if _usable(market, now):
                rows.append(build_row(market, now=now))

    best = {}
    for row in rows:
        key = row.get("slug") or row["question"]
        if key not in best or row["vol24h"] > best[key]["vol24h"]:
            best[key] = row
    ordered = sorted(best.values(), key=lambda r: (-r["vol24h"], r["question"]))
    return [attach_delta(row, previous) for row in ordered[:limit]]


def load_previous(path):
    """직전 data.json → (fetchedAt, {slug: {prob, label}}). 없거나 깨지면 (None, {})."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None, {}
    index = {}
    for market in doc.get("markets") or []:
        if not isinstance(market, dict):
            continue
        slug = market.get("slug")
        prob = market.get("prob")
        if slug and isinstance(prob, (int, float)):
            index[slug] = {"prob": float(prob), "label": market.get("probLabel")}
    return doc.get("fetchedAt"), index


def attach_delta(row, previous):
    """직전 스냅샷 대비 대표 확률 변화(퍼센트포인트). 라벨이 바뀌면 None."""
    entry = (previous or {}).get(row.get("slug"))
    row["prevProb"] = None
    row["delta"] = None
    if not entry or row.get("prob") is None:
        return row
    row["prevProb"] = entry["prob"]
    old_label = entry.get("label")
    new_label = row.get("probLabel")
    if old_label and new_label and old_label != new_label:
        return row
    row["delta"] = round(row["prob"] - entry["prob"], 2)
    return row


def write_atomic(path, payload):
    path = str(path)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def run(out_path, limit=DEFAULT_LIMIT, timeout=30, retries=3, now=None, previous_path=None):
    """data.json 생성. 성공 0, 데이터 없음 2 (기존 파일 보존).

    직전 스냅샷(previous_path 또는 기존 out_path)과 대표 확률을 비교해
    prevProb/delta(퍼센트포인트)를 붙인다. 3시간 주기 변화 레이더의 입력.
    """
    now = now or datetime.now(timezone.utc)
    errors = []
    previous_at, previous = load_previous(previous_path or out_path)
    if previous_path and not previous:
        print("[warn] previous snapshot not readable:", previous_path)
    events_url = (
        "%s?limit=40&closed=false&include_tags=true&order=volume24hr&ascending=false"
        % EVENTS_URL
    )
    markets_url = (
        "%s?limit=%d&closed=false&active=true&order=volume24hr&ascending=false"
        % (MARKETS_URL, max(limit * 2, 100))
    )

    rows = []
    try:
        events = fetch_json(events_url, timeout=timeout, retries=retries)
        rows = build_rows(events=events, now=now, limit=limit, previous=previous)
        print("[source] events → %d rows" % len(rows))
    except FetchError as exc:
        errors.append(str(exc))
        print("[warn] events source failed:", exc)

    if not rows:
        try:
            markets = fetch_json(markets_url, timeout=timeout, retries=retries)
            rows = build_rows(markets=markets, now=now, limit=limit, previous=previous)
            print("[source] markets fallback → %d rows" % len(rows))
        except FetchError as exc:
            errors.append(str(exc))
            print("[warn] markets source failed:", exc)

    if not rows:
        print("[error] no market data; keeping existing data.json untouched")
        for err in errors:
            print("[error]", err)
        return 2

    payload = {
        "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "gamma-api.polymarket.com",
        "count": len(rows),
        "previousFetchedAt": previous_at,
        "markets": rows,
    }
    write_atomic(out_path, payload)
    print("wrote %d markets → %s" % (len(rows), out_path))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    default_out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data.json")
    parser.add_argument("--out", default=os.path.normpath(default_out))
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--previous", default=None, help="직전 스냅샷 경로 (기본: --out 파일)")
    args = parser.parse_args(argv)
    return run(args.out, limit=args.limit, timeout=args.timeout, retries=args.retries,
               previous_path=args.previous)


if __name__ == "__main__":
    sys.exit(main())

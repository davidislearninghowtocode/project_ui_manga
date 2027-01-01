import json
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

API_URL = "https://api.jikan.moe/v4/manga"
MAX_PAGES = 8  # 8 * 25 = 200 top manga


def fetch_manga(max_pages: int = MAX_PAGES) -> list[dict]:
    records: dict[int, dict] = {}
    for page in range(1, max_pages + 1):
        params = {"page": page, "limit": 25, "order_by": "members", "sort": "desc"}
        for attempt in range(1, 4):
            try:
                resp = requests.get(API_URL, params=params, timeout=15)
                if resp.status_code == 429:
                    time.sleep(3)
                    continue
                if resp.status_code == 200:
                    for item in resp.json().get("data", []):
                        mid = item.get("mal_id")
                        if mid is not None:
                            records[int(mid)] = item
                    break
            except requests.RequestException:
                time.sleep(3)
        time.sleep(1.1)
    return list(records.values())


def chapter_bucket(ch) -> str:
    if not ch or ch <= 0:
        return "Unknown"
    if ch < 50:
        return "<50"
    if ch <= 150:
        return "50-150"
    if ch <= 300:
        return "150-300"
    return "300+"


def build_gold_payload(raw_items: list[dict]) -> dict:
    scores_all = [float(x["score"]) for x in raw_items if x.get("score") is not None]
    global_avg = sum(scores_all) / len(scores_all) if scores_all else 7.0

    staged = []
    for x in raw_items:
        score = float(x["score"]) if x.get("score") is not None else None
        voters = int(x.get("scored_by") or 0)
        members = int(x.get("members") or 0)
        favorites = int(x.get("favorites") or 0)
        is_pub = bool(x.get("publishing"))
        status = x.get("status") or "Unknown"
        status_group = "Publishing" if is_pub else ("Finished" if "finished" in status.lower() else "Other")
        w_score = round(((voters / (voters + 500)) * score + (500 / (voters + 500)) * global_avg), 2) if score is not None else None
        loyalty = round((favorites / members) * 100, 2) if members > 0 else 0.0
        engagement = round((voters / members) * 100, 2) if members > 0 else 0.0
        genres = [g["name"] for g in (x.get("genres") or []) if g.get("name")]
        demos = [d["name"] for d in (x.get("demographics") or []) if d.get("name")] or ["Unspecified"]
        img = (x.get("images") or {}).get("jpg", {}).get("large_image_url") or (x.get("images") or {}).get("jpg", {}).get("image_url")
        pub_from = (x.get("published") or {}).get("from") or ""
        pub_year = int(pub_from[:4]) if len(pub_from) >= 4 and pub_from[:4].isdigit() else None

        staged.append({
            "manga_id": int(x["mal_id"]),
            "title": x.get("title") or "Unknown",
            "manga_type": x.get("type") or "Unknown",
            "status_group": status_group,
            "is_publishing": is_pub,
            "chapter_bucket": chapter_bucket(x.get("chapters")),
            "total_chapters": x.get("chapters"),
            "published_year": pub_year,
            "score": score,
            "weighted_score": w_score,
            "total_voters": voters,
            "members": members,
            "favorites": favorites,
            "loyalty_rate": loyalty,
            "engagement_rate": engagement,
            "genres": genres,
            "demographics": demos,
            "image_url": img,
            "synopsis": x.get("synopsis"),
        })

    # KPI Summary
    sorted_scores = sorted(scores_all)
    p90 = sorted_scores[int(len(sorted_scores) * 0.9)] if sorted_scores else 0.0
    kpi_summary = {
        "total_titles": len(staged),
        "avg_score": round(global_avg, 2),
        "median_score": round(statistics.median(sorted_scores), 2) if sorted_scores else 0.0,
        "top_10_pct_score": round(p90, 2),
        "total_members": sum(s["members"] for s in staged),
        "avg_members_per_title": round(sum(s["members"] for s in staged) / max(len(staged), 1)),
        "avg_loyalty_rate": round(sum(s["loyalty_rate"] for s in staged) / max(len(staged), 1), 2),
        "avg_engagement_rate": round(sum(s["engagement_rate"] for s in staged) / max(len(staged), 1), 2),
        "publishing_pct": round((sum(1 for s in staged if s["is_publishing"]) / max(len(staged), 1)) * 100, 1),
        "last_updated_at": datetime.now(timezone.utc).isoformat(),
    }

    # Genre Market
    g_map: dict[str, list[dict]] = {}
    for s in staged:
        for g in s["genres"]:
            g_map.setdefault(g, []).append(s)

    genre_rows = []
    for gname, rows in g_map.items():
        sc = [r["score"] for r in rows if r["score"] is not None]
        wsc = [r["weighted_score"] for r in rows if r["weighted_score"] is not None]
        genre_rows.append({
            "genre_name": gname,
            "title_count": len(rows),
            "total_members": sum(r["members"] for r in rows),
            "avg_members": round(sum(r["members"] for r in rows) / len(rows)),
            "avg_score": round(sum(sc) / len(sc), 2) if sc else 0.0,
            "avg_weighted_score": round(sum(wsc) / len(wsc), 2) if wsc else 0.0,
            "avg_loyalty_rate": round(sum(r["loyalty_rate"] for r in rows) / len(rows), 2),
            "avg_engagement_rate": round(sum(r["engagement_rate"] for r in rows) / len(rows), 2),
        })

    med_titles = statistics.median([g["title_count"] for g in genre_rows]) if genre_rows else 0
    med_members = statistics.median([g["avg_members"] for g in genre_rows]) if genre_rows else 0
    for g in genre_rows:
        if g["avg_members"] >= med_members and g["title_count"] <= med_titles:
            g["market_quadrant"] = "Blue Ocean"
        elif g["avg_members"] >= med_members and g["title_count"] > med_titles:
            g["market_quadrant"] = "Saturated Leaders"
        elif g["avg_members"] < med_members and g["title_count"] <= med_titles:
            g["market_quadrant"] = "Niche Gems"
        else:
            g["market_quadrant"] = "Low Priority"
    genre_rows.sort(key=lambda r: r["avg_members"], reverse=True)

    # Demographic Market
    d_map: dict[str, list[dict]] = {}
    for s in staged:
        for d in s["demographics"]:
            d_map.setdefault(d, []).append(s)
    demo_rows = []
    for dname, rows in d_map.items():
        sc = [r["score"] for r in rows if r["score"] is not None]
        demo_rows.append({
            "demographic_name": dname,
            "title_count": len(rows),
            "total_members": sum(r["members"] for r in rows),
            "avg_members": round(sum(r["members"] for r in rows) / len(rows)),
            "avg_score": round(sum(sc) / len(sc), 2) if sc else 0.0,
            "avg_loyalty_rate": round(sum(r["loyalty_rate"] for r in rows) / len(rows), 2),
            "avg_engagement_rate": round(sum(r["engagement_rate"] for r in rows) / len(rows), 2),
        })
    demo_rows.sort(key=lambda r: r["total_members"], reverse=True)

    # Content Drivers
    cd_map: dict[tuple[str, str], list[dict]] = {}
    for s in staged:
        cd_map.setdefault((s["status_group"], s["chapter_bucket"]), []).append(s)
    driver_rows = []
    for (sg, cb), rows in cd_map.items():
        sc = [r["score"] for r in rows if r["score"] is not None]
        wsc = [r["weighted_score"] for r in rows if r["weighted_score"] is not None]
        driver_rows.append({
            "status_group": sg,
            "chapter_bucket": cb,
            "title_count": len(rows),
            "avg_score": round(sum(sc) / len(sc), 2) if sc else 0.0,
            "avg_weighted_score": round(sum(wsc) / len(wsc), 2) if wsc else 0.0,
            "avg_loyalty_rate": round(sum(r["loyalty_rate"] for r in rows) / len(rows), 2),
            "avg_engagement_rate": round(sum(r["engagement_rate"] for r in rows) / len(rows), 2),
            "avg_members": round(sum(r["members"] for r in rows) / len(rows)),
        })

    # Licensing Candidates
    scored_items = [s for s in staged if s["score"] is not None]
    members_sorted = sorted(s["members"] for s in scored_items)
    n_sc = max(len(members_sorted) - 1, 1)
    candidates = []
    for s in scored_items:
        prank = members_sorted.index(s["members"]) / n_sc
        opp = round(
            min(
                100.0,
                max(
                    0.0,
                    ((s["weighted_score"] - 5.0) / 4.5) * 50.0
                    + min(s["loyalty_rate"] / 10.0, 1.0) * 30.0
                    + (1.0 - prank) * 20.0,
                ),
            ),
            1,
        )
        tier = "Must License" if (opp >= 65 and s["members"] <= 100000) else ("Watchlist" if opp >= 55 else "Mainstream")
        candidates.append({**s, "opportunity_score": opp, "licensing_tier": tier})
    candidates.sort(key=lambda r: (r["opportunity_score"], r["weighted_score"]), reverse=True)

    return {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "kpi_summary": kpi_summary,
        "genre_market": genre_rows,
        "demographic_market": demo_rows,
        "content_drivers": driver_rows,
        "licensing_candidates": candidates,
    }


def sync_index_html(root: Path, gold: dict) -> None:
    html_path = root / "index.html"
    if not html_path.exists():
        return
    html = html_path.read_text(encoding="utf-8")

    kpi = gold["kpi_summary"]
    genres = gold["genre_market"]
    demos = gold["demographic_market"]
    drivers = gold["content_drivers"]
    candidates = gold["licensing_candidates"]
    total_titles = int(kpi["total_titles"])

    chapter_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    for dr in drivers:
        chapter_counts[dr["chapter_bucket"]] = chapter_counts.get(dr["chapter_bucket"], 0) + int(dr["title_count"])
        status_counts[dr["status_group"]] = status_counts.get(dr["status_group"], 0) + int(dr["title_count"])

    palette_styles = [
        ("var(--violet)", "var(--on-violet)"),
        ("var(--vermilion)", "var(--on-vermilion)"),
        ("var(--magenta)", "var(--on-magenta)"),
        ("var(--ink)", "var(--paper)"),
        ("var(--neutral-data)", "var(--ink)"),
    ]
    top_genres = [g["genre_name"] for g in genres[:5]]
    shapes = ["circle", "square", "triangle", "diamond", "hollow"]
    colors = ["var(--violet)", "var(--vermilion)", "var(--magenta)", "var(--ink)", "var(--ink-3)"]

    replacements = {
        "heroMatrix": {
            "total": total_titles,
            "region": [{"name": d["demographic_name"], "count": int(d["title_count"])} for d in demos[:4]],
            "assetSize": [{"name": k, "count": v} for k, v in chapter_counts.items()][:4],
            "role": [{"name": k, "count": v} for k, v in status_counts.items()][:4],
        },
        "sampleFunction": [
            {
                "name": d["demographic_name"],
                "value": max(round((int(d["title_count"]) / max(total_titles, 1)) * 100), 1),
                "color": palette_styles[i % len(palette_styles)][0],
                "text": palette_styles[i % len(palette_styles)][1],
            }
            for i, d in enumerate(demos[:5])
        ],
        "sampleRegion": [
            {
                "region": d["demographic_name"],
                "n": int(d["title_count"]),
                "share": round((int(d["title_count"]) / max(total_titles, 1)) * 100, 1),
                "medianBook": round(float(d["avg_score"] or 0), 2),
            }
            for d in demos[:4]
        ],
        "priorities": [
            {
                "item": g["genre_name"],
                "y2024": round(float(g["avg_loyalty_rate"] or 0) * 10, 1),
                "y2026": round(float(g["avg_engagement_rate"] or 0), 1),
            }
            for g in genres[:8]
        ],
        "pricing": {
            "sectors": [{"name": gname, "color": colors[i], "shape": shapes[i]} for i, gname in enumerate(top_genres)],
            "deals": [
                {
                    "id": idx,
                    "sector": next((g for g in top_genres if g in (c.get("genres") or [])), top_genres[0]),
                    "score": round(float(c["opportunity_score"] or 0), 1),
                    "bps": round(float(c["weighted_score"] or 0) * 20, 1),
                }
                for idx, c in enumerate(candidates[:30], start=1)
            ],
        },
        "markets": [
            {
                "market": g["genre_name"],
                "region": g["market_quadrant"],
                "n": int(g["title_count"]),
                "policy": round(float(g["avg_engagement_rate"] or 30.0), 1),
                "share": round(float(g["avg_score"] or 7.0), 2),
                "bps": round(float(g["avg_loyalty_rate"] or 1.0) * 10, 1),
                "delta": round(float(g["avg_weighted_score"] or 7.0) - 7.0, 2),
                "trend": [
                    round(float(g["avg_score"] or 7.0) - d, 2)
                    for d in (0.5, 0.3, 0.2, 0.1, 0.05, 0.0)
                ],
            }
            for g in genres
        ],
    }

    for key, val in replacements.items():
        pattern = rf"({key}:\s*)(\{{[\s\S]*?\}}|\[[\s\S]*?\])(?=\s*,\s*\n\s*[a-zA-Z]+:|\s*\n\s*\}};)"
        val_json = json.dumps(val, ensure_ascii=False, indent=8)
        html, _ = re.subn(pattern, lambda m: m.group(1) + val_json, html, count=1)

    html_path.write_text(html, encoding="utf-8")


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    raw_items = fetch_manga()
    if not raw_items:
        raise RuntimeError("Failed to fetch any manga records from Jikan API.")

    gold = build_gold_payload(raw_items)
    out_file = root / "data" / "mangaflow_gold.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(gold, ensure_ascii=False, indent=2), encoding="utf-8")
    sync_index_html(root, gold)
    print(f"Refreshed {len(raw_items)} manga records -> {out_file} and synced index.html")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""时长门禁：读取本次 CI run 各 job 的实际耗时，与 tests/ci-baseline.json 的阈值比较，超过即 FAIL（切片 0.7；测试计划 §5.2 R4）。

用法（在 CI Summary 作业里跑，需要 actions: read 权限与 GH_TOKEN）：
  python scripts/check_duration_budget.py --run-id "$GITHUB_RUN_ID"
  python scripts/check_duration_budget.py --run-id ID --print     只打印各 job 耗时（更新阈值时取数）

口径：job 耗时 = completed_at − started_at（GitHub Actions jobs API，含环境准备）；阈值按 job 名前缀匹配
（矩阵腿共享一个阈值，每腿都查）；结论为 skipped / 仍在运行的 job 不计（如 CI Summary 自身、非 refactor PR 上
跳过的 Coverage Gate）；阈值里有而本次 run 根本没有的 job 名 → FAIL（基线过期，job 改名后要同步）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tests" / "ci-baseline.json"


def fetch_jobs(run_id: int, repo: str, token: str) -> list[dict]:
    jobs: list[dict] = []
    page = 1
    while True:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100&page={page}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "User-Agent": "dsh-agent-ci"},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
        jobs.extend(data.get("jobs", []))
        if len(data.get("jobs", [])) < 100:
            return jobs
        page += 1


def secs(job: dict) -> int | None:
    s, e = job.get("started_at"), job.get("completed_at")
    if not s or not e:
        return None
    f = lambda x: dt.datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    return int((f(e) - f(s)).total_seconds())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id", type=int, required=True)
    ap.add_argument("--baseline", default=str(BASELINE))
    ap.add_argument("--print", action="store_true", help="只打印各 job 耗时，不判定")
    a = ap.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not (repo and token):
        print("FAIL 需要 GITHUB_REPOSITORY 与 GH_TOKEN（actions: read）")
        return 1
    jobs = fetch_jobs(a.run_id, repo, token)
    print("| job | 结论 | 耗时 | 阈值 |")
    print("|---|---|---|---|")
    if a.print:
        for j in sorted(jobs, key=lambda j: -(secs(j) or 0)):
            print(f"| {j['name']} | {j.get('conclusion')} | {secs(j)}s | – |")
        return 0
    base = json.loads(Path(a.baseline).read_text(encoding="utf-8"))
    rc = 0
    for key, limit in base["thresholds_s"].items():
        matched = [j for j in jobs if j["name"].startswith(key)]
        if not matched:
            print(f"FAIL 阈值项「{key}」在本次 run 里没有对应 job（基线过期，改 job 名后请同步 tests/ci-baseline.json）")
            rc = 1
            continue
        for j in matched:
            d = secs(j)
            if j.get("conclusion") in (None, "skipped") or d is None:
                print(f"| {j['name']} | {j.get('conclusion')} | – | {limit}s | 不计（跳过/运行中）")
                continue
            over = d > limit
            print(f"| {j['name']} | {j.get('conclusion')} | {d}s | {limit}s | {'**FAIL 超阈值**' if over else 'ok'} |")
            if over:
                rc = 1
    if rc:
        print(f"\nFAIL 时长门禁：阈值 = max(1.5 × 依据值, 依据值 + 30s)，依据与取整规则见 {Path(a.baseline).name}；"
              f"更新阈值须另开带 ci-baseline 标签的 PR。")
    else:
        print("\nPASS 时长门禁：所有 job 未超阈值")
    return rc


if __name__ == "__main__":
    sys.exit(main())

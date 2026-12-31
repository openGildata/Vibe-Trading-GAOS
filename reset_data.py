"""Vibe-Trading-GAOS 数据清理工具（只动本地 SQLite 业务/缓存表，不碰聚源/香农风险管理远端）。

用法（在项目根目录）：
    python reset_data.py                # 清业务数据：策略/版本/回测/影子账户（含诊断报告）
    python reset_data.py --cache        # 同上，再清空行情缓存（下次回测要重新取数，会慢）
    python reset_data.py --reports-only # 只清诊断结果与报告，保留策略/回测
    python reset_data.py --list         # 只看现在有多少数据，不删除
    python reset_data.py --yes          # 跳过二次确认（脚本/CI 里用）

清理后无需改代码：db.init_db() 启动时会自动建表，界面回到空系统。
"""
import argparse
import sys

from app import config, store

# 业务数据表：顺序即删除顺序（先子记录后主记录，避免留下孤儿行）
BUSINESS_TABLES = [
    "shadow_curve", "shadow_trade", "shadow_position", "shadow_account",
    "backtest_run", "strategy_version", "strategy",
]
# 行情缓存表（聚源 bars / 问数结果），删掉只是变慢，不丢业务数据
CACHE_TABLES = ["bars_cache", "data_cache"]


def _counts(tables: list[str]) -> dict[str, int]:
    """读表行数；表不存在按 0 计（返回的键即存在的表）。"""
    with store.conn() as c:
        have = {r["name"] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        return {t: c.execute(f"SELECT COUNT(*) AS n FROM `{t}`").fetchone()["n"]
                for t in tables if t in have}


def _delete(tables: list[str]) -> int:
    """按表清空（单事务），返回删除的总行数。"""
    with store.conn() as c:
        return sum(c.execute(f"DELETE FROM `{t}`").rowcount for t in tables)


def _report_count() -> int:
    """有报告正文的回测数（报告存 backtest_run.report_html，不再是容器内磁盘文件）。"""
    with store.conn() as c:
        return c.execute("SELECT COUNT(*) AS n FROM backtest_run "
                         "WHERE report_html IS NOT NULL").fetchone()["n"]


def _clear_reports() -> int:
    """清诊断结果与报告，回测本身保留：状态回到「可诊断」，不留点不开的死链。"""
    with store.conn() as c:
        return c.execute("UPDATE backtest_run SET diagnosis_status=NULL, "
                         "diagnosis_json=NULL, report_html=NULL "
                         "WHERE diagnosis_status IS NOT NULL OR diagnosis_json IS NOT NULL "
                         "OR report_html IS NOT NULL").rowcount


def _show(title: str, counts: dict[str, int]) -> None:
    print(f"  {title}：" + ("（空）" if not counts else
          "、".join(f"{t}={n}" for t, n in counts.items() if n)))


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 Vibe-Trading-GAOS 数据")
    ap.add_argument("--cache", action="store_true", help="同时清空行情缓存表")
    ap.add_argument("--reports-only", action="store_true",
                    help="只清诊断结果与报告，保留策略/回测")
    ap.add_argument("--list", action="store_true", help="只统计不删除")
    ap.add_argument("--yes", action="store_true", help="跳过确认")
    args = ap.parse_args()

    biz = _counts(BUSINESS_TABLES)
    cache = _counts(CACHE_TABLES)
    has_runs = "backtest_run" in biz
    reports = _report_count() if has_runs else 0

    print(f"数据库  sqlite://{config.DB_PATH}")
    _show("业务数据", biz)
    _show("行情缓存", cache)
    print(f"  诊断报告：{reports} 份（存于 backtest_run.report_html）")

    if args.list:
        return 0

    targets = []
    if args.reports_only:
        targets.append(f"{reports} 份诊断报告与诊断结果")
    else:
        targets.append(f"策略/版本/回测/影子账户 全部业务数据（含 {reports} 份诊断报告）")
        if args.cache:
            targets.append("行情缓存")
    print("\n将删除：" + " + ".join(targets))

    if not args.yes:
        if input("确认执行？输入 yes 继续：").strip().lower() != "yes":
            print("已取消，未做任何改动。")
            return 1

    if args.reports_only:
        n = _clear_reports() if has_runs else 0
        print(f"已清空 {n} 条诊断结果与报告（策略/回测保留，可重新发起诊断）。")
        return 0

    n = _delete(BUSINESS_TABLES)
    print(f"业务数据已清空：删除 {n} 行（剩余 {sum(_counts(BUSINESS_TABLES).values())}）")
    if args.cache and cache:
        m = _delete(CACHE_TABLES)
        print(f"行情缓存已清空：删除 {m} 行（下次回测将重新向聚源取数）")
    print(f"诊断报告随回测整行删除（原有 {reports} 份）。")
    print("\n完成。重启服务后界面即为空系统（表会在启动时自动重建）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

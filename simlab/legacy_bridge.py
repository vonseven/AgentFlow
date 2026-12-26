"""M0 历史现场只读解释器（simlab.legacy_bridge）。

只读解析旧版 `推演总控与审计` 与三组历史推演副本，
能够准确解释旧 45 轮有效封存（3 准备轮 + 42 正式事件）、剧本 3 初跑 2 个被替代尝试及 9 组双端回执，
对旧版未采集的字段统一标注为“历史未采集”，绝不修改历史现场或补造新格式记录。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .io_utils import sha256_file


def _jread(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def inspect_legacy_rehearsal(legacy_control_dir: Path, *, parent_dir: Path | None = None) -> dict[str, Any]:
    """只读解释历史首版推演现场（零写入，不导入任何旧版脚本）。"""
    ctrl = legacy_control_dir.resolve()
    base_parent = (parent_dir or ctrl.parent).resolve()
    cases: list[dict[str, Any]] = []
    totals = {
        "prep_sealed": 0,
        "formal_sealed": 0,
        "valid_sealed_total": 0,
        "replaced_attempts": 0,
        "receipts_total": 0,
        "receipts_dual_matched": 0,
    }

    for cid in (1, 2, 3):
        vdir = ctrl / f"剧本{cid}"
        cfg_path = vdir / "配置.json"
        if not cfg_path.is_file():
            continue
        cfg = _jread(cfg_path)
        rep_root = base_parent / cfg["root"]
        pkg_dir = rep_root / "_ai_workspace" / "推演包"
        ev_dir = pkg_dir / "过程证据"

        sealed_list: list[dict[str, Any]] = []
        if ev_dir.is_dir():
            for sub in sorted(ev_dir.iterdir()):
                seal_p = sub / "封存.json"
                if seal_p.is_file():
                    z = _jread(seal_p)
                    is_prep = z.get("id") == "E00"
                    sealed_list.append(
                        {
                            "event_id": z.get("id"),
                            "kind": "prep" if is_prep else "formal",
                            "mode": z.get("card", {}).get("mode"),
                            "commit": z.get("commit"),
                            "code": z.get("code"),
                            "tries": z.get("tries"),
                            "sealed_at": z.get("time"),
                            "canonical_sha256": "历史未采集",
                            "isolation_mode": "历史未采集",
                        }
                    )

        prep_n = sum(1 for x in sealed_list if x["kind"] == "prep")
        formal_n = sum(1 for x in sealed_list if x["kind"] == "formal")

        # 核对 3 组双端回执
        receipts: list[dict[str, Any]] = []
        for g in (1, 2, 3):
            r_ctrl = vdir / "已签发" / f"G{g}.json"
            r_rep = pkg_dir / "审核回执" / f"G{g}.json"
            exists_both = r_ctrl.is_file() and r_rep.is_file()
            matched = exists_both and sha256_file(r_ctrl) == sha256_file(r_rep)
            d = _jread(r_ctrl) if r_ctrl.is_file() else {}
            receipts.append(
                {
                    "gate_id": f"G{g}",
                    "ctrl_exists": r_ctrl.is_file(),
                    "replica_exists": r_rep.is_file(),
                    "dual_sha256_match": matched,
                    "commit": d.get("commit"),
                    "issued_at": d.get("time"),
                    "embedded_next_cards_count": len(d.get("packet", {}).get("cards", [])),
                }
            )
            if r_ctrl.is_file():
                totals["receipts_total"] += 1
            if matched:
                totals["receipts_dual_matched"] += 1

        # 检查被替代的故障尝试（如剧本 3 G1 初跑故障封存清单）
        replaced_attempts: list[dict[str, Any]] = []
        fail_manifest = vdir / "G1-初跑故障封存清单.json"
        if fail_manifest.is_file():
            fm = _jread(fail_manifest)
            # 初跑沿用同一 E00/E01，真正被重放替代的是 E02 与 E03 两轮
            for eid in ("E02", "E03"):
                key = f"_ai_workspace/推演包/过程证据/{eid}/封存.json"
                if key in fm.get("key_file_sha256", {}):
                    replaced_attempts.append(
                        {
                            "event_id": eid,
                            "archived_seal_sha256": fm["key_file_sha256"][key],
                            "archived_head_commit": fm.get("archived_head_commit"),
                            "replay_base_commit": fm.get("replay_base_commit"),
                            "reason": fm.get("authorized_by"),
                        }
                    )

        totals["prep_sealed"] += prep_n
        totals["formal_sealed"] += formal_n
        totals["valid_sealed_total"] += len(sealed_list)
        totals["replaced_attempts"] += len(replaced_attempts)

        cases.append(
            {
                "legacy_id": cid,
                "project": cfg["project"],
                "base_commit": cfg["base"],
                "gates": cfg["gates"],
                "prep_sealed": prep_n,
                "formal_sealed": formal_n,
                "valid_sealed_total": len(sealed_list),
                "replaced_attempts": replaced_attempts,
                "receipts": receipts,
                "uncollected_v2_fields": {
                    "random_seed": "历史未采集",
                    "host_command_audit_log": "历史未采集",
                    "token_usage": "历史未采集",
                    "canonical_text_digest": "历史未采集",
                },
            }
        )

    return {
        "read_only": True,
        "legacy_control_dir": str(ctrl),
        "totals": totals,
        "cases": cases,
    }

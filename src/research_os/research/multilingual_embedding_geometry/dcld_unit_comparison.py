"""2026-09-20のDCLD尺度比較（4条件）の保存済み結果を、評価コードを実行せずに取り込む。"""

import csv
import io
import itertools
import math
import statistics
from pathlib import Path

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical, digest, parse_json
from research_os.domain.services.git_reader import IGitReader
from research_os.research.multilingual_embedding_geometry.report import KIND

ASSETS = "experiments/logbook/assets/2026-09-20_dcld-unit-external-validation"
LOGBOOK = "experiments/logbook/2026-09-20_dcld-unit-external-validation.md"
DATASET = "massive_v1.1_12langs_132b8d68"
EMBEDDING = "pool-mean_layer-last_len-128"
CONDITIONS = tuple(itertools.product(("labse", "xlmr"), ("none", "unit")))

# 研究のproject IDを multilingual-embedding-geometry に変える前（2026-09-20）に取り込み、
# Notion・Slackへ同期済みの記録と同じIDにする。IDはハッシュ固定の証拠に含まれるため、
# 変えると再取り込みが別の記録・別のNotionページになる。
RECORDED_PROJECT_ID = "dclg"
EXPERIMENT_ID = "DCLG-2026-09-20-UNIT-COMPARISON"


def require(condition, message):
    if not condition:
        raise ResearchError(f"DCLD尺度比較の取り込み: {message}")


def number(value, label, low=-math.inf, high=math.inf):
    require(not isinstance(value, bool), f"{label}: boolは数値として扱いません")
    try:
        result = float(value)
    except TypeError, ValueError, OverflowError:
        raise ResearchError(f"DCLG取り込み: {label}: 数値がありません") from None
    require(math.isfinite(result) and low <= result <= high, f"{label}: 数値が範囲外です")
    return result


def close(actual, expected, label):
    require(
        math.isclose(number(actual, label), number(expected, label), rel_tol=1e-10, abs_tol=1e-12),
        f"{label}: 集計表・元CSV・manifestが一致しません",
    )


def csv_rows(data):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    require(
        bool(reader.fieldnames) and len(set(reader.fieldnames)) == len(reader.fieldnames),
        "CSVヘッダーが不正です",
    )
    rows = list(reader)
    require(
        all(None not in row and None not in row.values() for row in rows), "CSVの列数が一致しません"
    )
    return rows


def load_dcld_unit_comparison(repository, revision=1, *, git: IGitReader):
    require(type(revision) is int and revision > 0, "revisionは正の整数にしてください")
    root = Path(repository).expanduser().resolve(strict=True)
    blobs = {}
    sources = {}

    def read(relative):
        require(
            not Path(relative).is_absolute() and ".." not in Path(relative).parts,
            "出典がリポジトリ外です",
        )
        path = (root / relative).resolve(strict=True)
        require(
            not Path(relative).is_absolute() and path.is_relative_to(root), "出典がリポジトリ外です"
        )
        key = "sources/" + relative
        if key not in blobs:
            blobs[key] = path.read_bytes()
            sources[relative] = {"sha256": digest(blobs[key]), "evidence": key}
        return blobs[key]

    audit = parse_json(read(f"{ASSETS}/audit.json"))
    require(
        audit.get("experiment_date") == "2026-09-20"
        and audit.get("dataset_key") == DATASET
        and audit.get("embedding_key") == EMBEDDING,
        "対応する実験のauditではありません",
    )
    require(
        audit.get("seed") == 42 and audit.get("domain_permutations") == 5000,
        "auditの検定条件が異なります",
    )
    artifact_hashes = audit.get("artifact_sha256")
    code_hashes = audit.get("code_sha256")
    require(isinstance(artifact_hashes, dict) and bool(artifact_hashes), "出典ハッシュがありません")
    require(
        isinstance(code_hashes, dict) and "src/dclg/dcld_external_validation.py" in code_hashes,
        "評価コードのハッシュがありません",
    )
    for relative, expected in artifact_hashes.items():
        require(digest(read(relative)) == expected, f"出典ハッシュ不一致: {relative}")
    # Preserve matching historical source bytes, never claim the current HEAD ran the experiment.
    code_provenance = {}
    for relative, expected in code_hashes.items():
        require(
            not Path(relative).is_absolute() and ".." not in Path(relative).parts,
            "コード参照が範囲外です",
        )
        path = (root / relative).resolve(strict=True)
        require(
            not Path(relative).is_absolute() and path.is_relative_to(root), "コード参照が範囲外です"
        )
        data = path.read_bytes()
        matched_at = "current-file"
        if digest(data) != expected:
            # This commit was identified during read-only discovery of this specific experiment.
            data = git.show(
                root,
                f"156c0b4:{relative}",
                timeout=15,
                error=f"実験時のコードを復元できません: {relative}",
            )
            matched_at = "git-object:156c0b4"
        require(digest(data) == expected, f"実験時のコードハッシュ不一致: {relative}")
        evidence = "recorded-code/" + relative
        blobs[evidence] = data
        code_provenance[relative] = {
            "sha256": expected,
            "evidence": evidence,
            "matched_at": matched_at,
        }
    read(LOGBOOK)
    comparison = csv_rows(read(f"{ASSETS}/comparison.csv"))
    by_condition = {(row["model"], row["centroid_normalization"]): row for row in comparison}
    require(
        len(comparison) == 4 and set(by_condition) == set(CONDITIONS),
        "比較表に4条件が一意にそろっていません",
    )
    public_held = csv_rows(read(f"{ASSETS}/held_out_locale_results.csv"))
    public_pairs = csv_rows(read(f"{ASSETS}/pair_specific_results.csv"))
    require(len(public_held) == 48 and len(public_pairs) == 264, "公開用詳細表の行数が一致しません")
    conditions = []
    common_scope = None
    for model, mode in CONDITIONS:
        folder = f"artifacts/{DATASET}/retrieval/{model}/{EMBEDDING}/test-to-test"
        if mode == "unit":
            folder += "/dcld_external_validation_unit/train"
        manifest_path = folder + "/dcld_external_validation_manifest.json"
        require(manifest_path in artifact_hashes, "manifestがauditの対象外です")
        manifest = parse_json(read(manifest_path))
        metadata = {
            "model": model,
            "embedding_key": EMBEDDING,
            "centroid_split": "train",
            "retrieval_query_split": "test",
            "retrieval_target_split": "test",
            "candidate_scope": "all",
        }
        for key, value in metadata.items():
            require(
                manifest.get("model_key" if key == "model" else key) == value,
                f"{model}/{mode}: {key}不一致",
            )
        # The legacy none manifest omits the field; its exact bytes are verified against audit.
        require(manifest.get("centroid_normalization", "none") == mode, "正規化条件が一致しません")
        locales, domains = manifest["locales"], manifest["domains"]
        require(
            len(locales) == len(set(locales)) == 12 and len(domains) == len(set(domains)) == 18,
            "言語・分野集合が不正です",
        )
        scope = (locales, domains)
        if common_scope is None:
            common_scope = scope
        require(scope == common_scope, "条件間の言語・分野集合が異なります")
        permutation = manifest["permutation_tests"]["held_out_locale"]
        require(
            permutation["n_permutations"] == 5000
            and permutation["seed"] == 42
            and permutation["p_value_tail"] == "two-sided",
            "順列検定条件が一致しません",
        )
        tables = {}
        for label, expected_count in (
            ("held_out_locale_details", 216),
            ("held_out_locale_summary", 12),
            ("pair_specific_details", 1188),
            ("pair_specific_summary", 66),
        ):
            name = f"dcld_external_validation_{label}.csv"
            require(manifest["outputs"][label] == name, "manifestの出力名が未対応です")
            relative = folder + "/" + name
            require(relative in artifact_hashes, "結果CSVがauditの対象外です")
            rows = csv_rows(read(relative))
            require(
                len(rows) == manifest["row_counts"][label] == expected_count,
                f"{label}: 行数が一致しません",
            )
            for row in rows:
                require(
                    all(row.get(key) == value for key, value in metadata.items()),
                    f"{label}: 評価条件が混在しています",
                )
                require(
                    row.get("centroid_normalization", "none") == mode,
                    f"{label}: 正規化条件が混在しています",
                )
                if label.endswith("details"):
                    text_fields = set(metadata) | {
                        "centroid_normalization",
                        "held_out_locale",
                        "locale_a",
                        "locale_b",
                        "domain",
                    }
                    for key, value in row.items():
                        if key not in text_fields:
                            number(
                                value,
                                f"{label}.{key}",
                                0 if "recall" in key else -math.inf,
                                1 if "recall" in key else math.inf,
                            )
            tables[label] = rows
        held, pairs = tables["held_out_locale_summary"], tables["pair_specific_summary"]
        expected_pairs = set(itertools.combinations(locales, 2))
        require({r["held_out_locale"] for r in held} == set(locales), "言語の欠測・重複があります")
        require(
            {(r["locale_a"], r["locale_b"]) for r in pairs} == expected_pairs,
            "言語ペアの欠測・重複があります",
        )
        require(
            {(r["held_out_locale"], r["domain"]) for r in tables["held_out_locale_details"]}
            == set(itertools.product(locales, domains)),
            "言語×分野の欠測・重複があります",
        )
        require(
            {(r["locale_a"], r["locale_b"], r["domain"]) for r in tables["pair_specific_details"]}
            == {(a, b, d) for a, b in expected_pairs for d in domains},
            "言語ペア×分野の欠測・重複があります",
        )
        for row in held + pairs:
            for key, value in (("n_domains", 18), ("n_permutations", 5000), ("seed", 42)):
                close(row[key], value, key)
            require(row["p_value_tail"] == "two-sided", "片側・両側の条件が一致しません")
            number(row["spearman_r"], "spearman_r", -1, 1)
            for key in (
                "spearman_p_value",
                "domain_label_permutation_p_value",
                "domain_label_permutation_bh_q_value",
            ):
                number(row[key], key, 0, 1)
        for row in held:
            number(row["domain_label_permutation_by_q_value"], "BY q", 0, 1)
            close(row["n_predictor_locales"], 11, "n_predictor_locales")
            close(row["directed_pairs_per_domain"], 22, "directed_pairs_per_domain")
        # Compare the public tables to saved source rows by their scientific identities.
        for exported, original, identity in (
            (public_held, held, ("held_out_locale",)),
            (public_pairs, pairs, ("locale_a", "locale_b")),
        ):
            subset = [
                r for r in exported if r["model"] == model and r["centroid_normalization"] == mode
            ]
            keyed = {tuple(r[k] for k in identity): r for r in subset}
            require(
                len(keyed) == len(subset) == len(original), "公開用詳細表に欠測・重複があります"
            )
            for row in original:
                key = tuple(row[k] for k in identity)
                require(key in keyed, "公開用詳細表の条件が一致しません")
                for field, value in row.items():
                    other = keyed[key].get(field)
                    if (
                        field in metadata
                        or field in identity
                        or field in ("p_value_tail", "centroid_normalization")
                    ):
                        require(other == value, f"公開表の{field}が一致しません")
                    else:
                        close(other, value, field)
        hr = [number(row["spearman_r"], "rho") for row in held]
        pr = [number(row["spearman_r"], "rho") for row in pairs]
        primary = manifest["pair_specific_analysis"]["primary_inference"]
        primary_test = manifest["permutation_tests"]["pair_aggregate_primary"]
        p_value = number(primary["two_sided_permutation_p_value"], "共有分野順列p", 0, 1)
        close(primary["observed_mean_spearman_r"], statistics.mean(pr), "manifest平均rho")
        for field, expected in (
            ("n_pairs", 66),
            ("n_permutations", 5000),
            ("seed", 42),
            ("observed_mean_spearman_r", statistics.mean(pr)),
            ("two_sided_permutation_p_value", p_value),
        ):
            close(primary_test[field], expected, field)
        require(
            primary_test["permutation_unit"] == primary["permutation_unit"],
            "主検定の単位が一致しません",
        )
        require(
            "common" in primary["permutation_unit"] and "domain" in primary["permutation_unit"],
            "共有分野検定ではありません",
        )
        for row in pairs:
            close(row["aggregate_mean_spearman_r"], statistics.mean(pr), "CSV平均rho")
            close(row["shared_domain_label_permutation_p_value"], p_value, "CSV主検定p")
        calculated = {
            "held_rho_min": min(hr),
            "held_rho_median": statistics.median(hr),
            "held_rho_max": max(hr),
            "held_negative": sum(v < 0 for v in hr),
            "held_p_lt_0_05": sum(
                float(r["domain_label_permutation_p_value"]) < 0.05 for r in held
            ),
            "held_bh_q_lt_0_05": sum(
                float(r["domain_label_permutation_bh_q_value"]) < 0.05 for r in held
            ),
            "held_by_q_lt_0_05": sum(
                float(r["domain_label_permutation_by_q_value"]) < 0.05 for r in held
            ),
            "pair_rho_mean": statistics.mean(pr),
            "pair_rho_min": min(pr),
            "pair_rho_median": statistics.median(pr),
            "pair_rho_max": max(pr),
            "pair_negative": sum(v < 0 for v in pr),
            "pair_shared_domain_p": p_value,
        }
        for field, value in calculated.items():
            close(by_condition[(model, mode)][field], value, f"{model}/{mode}/{field}")
        for field, source in (
            ("negative_count", "held_negative"),
            ("permutation_p_lt_0_05", "held_p_lt_0_05"),
            ("bh_q_lt_0_05", "held_bh_q_lt_0_05"),
            ("by_q_lt_0_05", "held_by_q_lt_0_05"),
        ):
            close(
                manifest["held_out_locale_analysis"]["summary"][field],
                calculated[source],
                f"manifest.{field}",
            )
        for name, values in (("held_out_locale_analysis", hr), ("pair_specific_analysis", pr)):
            saved = manifest[name]["summary"]
            for field, value in (
                ("spearman_r_min", min(values)),
                ("spearman_r_median", statistics.median(values)),
                ("spearman_r_max", max(values)),
                ("spearman_r_mean", statistics.mean(values)),
            ):
                close(saved[field], value, f"{name}.{field}")
        conditions.append(
            {
                "model": model,
                "centroid_normalization": mode,
                "metrics": calculated,
                "held_out_count": 12,
                "pair_count": 66,
                "domain_count": 18,
                "manifest": "sources/" + manifest_path,
                "metadata": metadata,
                "locales": locales,
                "domains": domains,
                "permutation": permutation,
                "primary_pair_test": primary_test,
            }
        )
    spec = {
        "schema_version": 1,
        "adapter": "dclg-unit-comparison-v1",
        "project_id": RECORDED_PROJECT_ID,
        "experiment_id": EXPERIMENT_ID,
        "revision": revision,
        "repository": str(root),
        "experiment_date_source": LOGBOOK,
        "code_commit": None,
        "question": "中心化ベクトルの長さをそろえても、DCLDと検索性能の関係は残るか",
        "evaluation": {
            "metric": "Spearman rho / permutation p / BY q count",
            "unit": "dimensionless",
            "aggregation": "separate_conditions",
            "evaluator_revision": code_hashes["src/dclg/dcld_external_validation.py"],
        },
    }
    summary = {
        "kind": KIND,
        "validation_status": "VALID",
        "value": None,
        "planned_conditions": 4,
        "validated_conditions": 4,
        "conditions": conditions,
        "sources": sources,
        "recorded_code": code_provenance,
        "validation_scope": "保存済み出典のハッシュ、条件・行数・評価単位、既存集計値の相互照合。指標と順列検定の再実行はしない。",
    }
    blobs["import.json"] = (canonical(spec) + "\n").encode()
    snapshot = digest(canonical({name: digest(data) for name, data in blobs.items()}).encode())
    return spec, summary, blobs, snapshot

"""DCLD尺度比較の取り込みを合成データで検査する。研究リポジトリ・モデルは不要。"""

import csv
import io
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import digest
from research_os.domain.services.reports import render_context
from research_os.infrastructures.git.vcs import GitReader
from research_os.infrastructures.sqlite.backup import create_backup, restore_backup
from research_os.infrastructures.sqlite.store import Store
from research_os.research.multilingual_embedding_geometry.dcld_unit_comparison import (
    ASSETS,
    CONDITIONS,
    DATASET,
    EMBEDDING,
    LOGBOOK,
    load_dcld_unit_comparison,
)


class DcldUnitComparisonTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "research"
        self.store = Store(self.root / "state")
        self.hashes = {}
        locales = [f"locale-{i}" for i in range(12)]
        domains = [f"domain-{i}" for i in range(18)]
        comparison, all_held, all_pairs = [], [], []
        for index, (model, mode) in enumerate(CONDITIONS):
            folder = f"artifacts/{DATASET}/retrieval/{model}/{EMBEDDING}/test-to-test"
            if mode == "unit":
                folder += "/dcld_external_validation_unit/train"
            metadata = {
                "model": model,
                "embedding_key": EMBEDDING,
                "centroid_split": "train",
                "retrieval_query_split": "test",
                "retrieval_target_split": "test",
                "candidate_scope": "all",
            }
            rho = -(index + 1) / 10
            stats = {
                "spearman_r": rho,
                "spearman_p_value": 0.5,
                "domain_label_permutation_p_value": 0.5,
                "domain_label_permutation_bh_q_value": 0.6,
                "n_domains": 18,
                "n_permutations": 5000,
                "seed": 42,
                "p_value_tail": "two-sided",
            }
            held = [
                {
                    **metadata,
                    "held_out_locale": locale,
                    **stats,
                    "domain_label_permutation_by_q_value": 0.7,
                    "n_predictor_locales": 11,
                    "directed_pairs_per_domain": 22,
                }
                for locale in locales
            ]
            pairs = [
                {
                    **metadata,
                    "locale_a": a,
                    "locale_b": b,
                    **stats,
                    "aggregate_mean_spearman_r": rho,
                    "shared_domain_label_permutation_p_value": 0.2,
                }
                for a, b in itertools.combinations(locales, 2)
            ]
            held_details = [
                {
                    **metadata,
                    "held_out_locale": locale,
                    "domain": domain,
                    "mean_recall_at_1_involving_held_out": 0.5,
                }
                for locale, domain in itertools.product(locales, domains)
            ]
            pair_details = [
                {
                    **metadata,
                    "locale_a": a,
                    "locale_b": b,
                    "domain": domain,
                    "bidirectional_mean_recall_at_1": 0.5,
                }
                for a, b in itertools.combinations(locales, 2)
                for domain in domains
            ]
            tables = {
                "held_out_locale_summary": held,
                "pair_specific_summary": pairs,
                "held_out_locale_details": held_details,
                "pair_specific_details": pair_details,
            }
            for rows in tables.values():
                if mode == "unit":
                    for row in rows:
                        row["centroid_normalization"] = mode
            primary = {
                "observed_mean_spearman_r": rho,
                "two_sided_permutation_p_value": 0.2,
                "permutation_unit": "one common domain-label permutation applied jointly to every locale pair",
            }
            distribution = {
                "spearman_r_min": rho,
                "spearman_r_median": rho,
                "spearman_r_max": rho,
                "spearman_r_mean": rho,
            }
            manifest = {
                "model_key": model,
                **{k: v for k, v in metadata.items() if k != "model"},
                "locales": locales,
                "domains": domains,
                "permutation_tests": {
                    "held_out_locale": {
                        "n_permutations": 5000,
                        "seed": 42,
                        "p_value_tail": "two-sided",
                    },
                    "pair_aggregate_primary": {
                        **primary,
                        "n_pairs": 66,
                        "n_permutations": 5000,
                        "seed": 42,
                    },
                },
                "held_out_locale_analysis": {
                    "summary": {
                        **distribution,
                        "negative_count": 12,
                        "permutation_p_lt_0_05": 0,
                        "bh_q_lt_0_05": 0,
                        "by_q_lt_0_05": 0,
                    }
                },
                "pair_specific_analysis": {"summary": distribution, "primary_inference": primary},
                "row_counts": {key: len(rows) for key, rows in tables.items()},
                "outputs": {key: f"dcld_external_validation_{key}.csv" for key in tables},
            }
            if mode == "unit":
                manifest["centroid_normalization"] = mode
            for key, rows in tables.items():
                self.write_csv(folder + "/" + manifest["outputs"][key], rows, audited=True)
            self.write_json(
                folder + "/dcld_external_validation_manifest.json", manifest, audited=True
            )
            all_held.extend({**row, "centroid_normalization": mode} for row in held)
            all_pairs.extend({**row, "centroid_normalization": mode} for row in pairs)
            comparison.append(
                {
                    "model": model,
                    "centroid_normalization": mode,
                    "held_rho_min": rho,
                    "held_rho_median": rho,
                    "held_rho_max": rho,
                    "held_negative": 12,
                    "held_p_lt_0_05": 0,
                    "held_bh_q_lt_0_05": 0,
                    "held_by_q_lt_0_05": 0,
                    "pair_rho_mean": rho,
                    "pair_rho_min": rho,
                    "pair_rho_median": rho,
                    "pair_rho_max": rho,
                    "pair_negative": 66,
                    "pair_shared_domain_p": 0.2,
                }
            )
        self.write_csv(f"{ASSETS}/comparison.csv", comparison)
        self.write_csv(f"{ASSETS}/held_out_locale_results.csv", all_held)
        self.write_csv(f"{ASSETS}/pair_specific_results.csv", all_pairs)
        self.code = b"raise RuntimeError('Do not execute research code')\n"
        self.write("src/dclg/dcld_external_validation.py", self.code)
        self.write(LOGBOOK, b"# Synthetic logbook\n")
        self.audit = {
            "experiment_date": "2026-09-20",
            "dataset_key": DATASET,
            "embedding_key": EMBEDDING,
            "seed": 42,
            "domain_permutations": 5000,
            "artifact_sha256": self.hashes,
            "code_sha256": {"src/dclg/dcld_external_validation.py": digest(self.code)},
        }
        self.write_json(f"{ASSETS}/audit.json", self.audit)

    def write(self, relative, data, audited=False):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if audited:
            self.hashes[relative] = digest(data)

    def write_json(self, relative, data, audited=False):
        self.write(relative, json.dumps(data).encode(), audited)

    def write_csv(self, relative, rows, audited=False):
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        self.write(relative, output.getvalue().encode(), audited)

    def mutate_csv(self, relative, mutate, update_audit=False):
        rows = list(csv.DictReader(io.StringIO((self.repo / relative).read_text())))
        mutate(rows)
        self.write_csv(relative, rows, audited=update_audit)
        if update_audit:
            self.write_json(f"{ASSETS}/audit.json", self.audit)

    def test_import_has_four_conditions_no_global_mean_and_survives_restore(self):
        record, created = self.store.save_import(
            *load_dcld_unit_comparison(self.repo, git=GitReader())
        )
        self.assertTrue(created)
        self.assertIsNone(record["approval_reference"])
        self.assertIsNone(record["spec"]["code_commit"])
        self.assertIsNone(record["summary"]["value"])
        self.assertEqual(record["summary"]["validated_conditions"], 4)
        self.assertEqual(
            [c["metrics"]["pair_rho_mean"] for c in record["summary"]["conditions"]],
            [-0.1, -0.2, -0.3, -0.4],
        )
        self.assertFalse(
            self.store.save_import(*load_dcld_unit_comparison(self.repo, git=GitReader()))[1]
        )
        self.store.verify(record)
        report = (Path(record["artifact_path"]) / "report.md").read_text()
        self.assertIn("BY", report)
        self.assertIn("66ペア", report)
        self.assertIn("条件間の平均なし", render_context([record], "test"))
        create_backup(self.store, self.root / "backup")
        restore_backup(self.root / "backup", self.root / "restored")
        restored = Store(self.root / "restored")
        restored.verify(restored.records()[0])

    def test_changed_artifact_fails_before_catalog_write(self):
        relative = next(iter(self.hashes))
        (self.repo / relative).write_bytes(b"changed")
        with self.assertRaisesRegex(ResearchError, "ハッシュ不一致"):
            self.store.save_import(*load_dcld_unit_comparison(self.repo, git=GitReader()))
        self.assertFalse(self.store.root.exists())

    def test_wrong_comparison_and_nan_rejected(self):
        for value in ("0.9", "nan"):
            self.mutate_csv(
                f"{ASSETS}/comparison.csv",
                lambda rows, value=value: rows[0].update(pair_rho_mean=value),
            )
            with self.assertRaises(ResearchError):
                load_dcld_unit_comparison(self.repo, git=GitReader())

    def test_duplicate_condition_rejected(self):
        self.mutate_csv(f"{ASSETS}/comparison.csv", lambda rows: rows.__setitem__(1, dict(rows[0])))
        with self.assertRaisesRegex(ResearchError, "4条件"):
            load_dcld_unit_comparison(self.repo, git=GitReader())

    def test_wrong_public_detail_rejected(self):
        self.mutate_csv(
            f"{ASSETS}/held_out_locale_results.csv", lambda rows: rows[0].update(spearman_r="0.7")
        )
        with self.assertRaises(ResearchError):
            load_dcld_unit_comparison(self.repo, git=GitReader())

    def test_duplicate_pair_even_with_updated_audit_rejected(self):
        relative = next(name for name in self.hashes if name.endswith("pair_specific_summary.csv"))
        self.mutate_csv(
            relative, lambda rows: rows.__setitem__(1, dict(rows[0])), update_audit=True
        )
        with self.assertRaisesRegex(ResearchError, "ペアの欠測・重複"):
            load_dcld_unit_comparison(self.repo, git=GitReader())

    def test_metadata_mix_even_with_updated_audit_rejected(self):
        relative = next(
            name for name in self.hashes if name.endswith("held_out_locale_summary.csv")
        )
        self.mutate_csv(
            relative, lambda rows: rows[0].update(candidate_scope="same-domain"), update_audit=True
        )
        with self.assertRaisesRegex(ResearchError, "評価条件が混在"):
            load_dcld_unit_comparison(self.repo, git=GitReader())

    def test_nonfinite_detail_even_with_updated_audit_rejected(self):
        relative = next(
            name for name in self.hashes if name.endswith("held_out_locale_details.csv")
        )
        self.mutate_csv(
            relative,
            lambda rows: rows[0].update(mean_recall_at_1_involving_held_out="nan"),
            update_audit=True,
        )
        with self.assertRaisesRegex(ResearchError, "範囲外"):
            load_dcld_unit_comparison(self.repo, git=GitReader())

    def test_recorded_code_restored_from_git_without_executing_it(self):
        self.write("src/dclg/dcld_external_validation.py", b"changed current code")
        with patch.object(GitReader, "show", return_value=self.code) as run:
            _, summary, blobs, _ = load_dcld_unit_comparison(self.repo, git=GitReader())
            self.assertEqual(
                summary["recorded_code"]["src/dclg/dcld_external_validation.py"]["matched_at"],
                "git-object:156c0b4",
            )
            self.assertIn(self.code, blobs.values())
            self.assertEqual(run.call_args.args[1], "156c0b4:src/dclg/dcld_external_validation.py")

    def test_source_path_escape_rejected(self):
        outside = self.root / "private"
        outside.write_bytes(b"private")
        self.hashes["../private"] = digest(b"private")
        self.write_json(f"{ASSETS}/audit.json", self.audit)
        with self.assertRaisesRegex(ResearchError, "リポジトリ外"):
            load_dcld_unit_comparison(self.repo, git=GitReader())

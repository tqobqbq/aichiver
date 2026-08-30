#!/usr/bin/env python3
"""Freeze, evaluate, and durably seal the learning/frontier benchmark."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Sequence

from benchmarks.g2.learning_frontier import (
    LearningFrontierInputError,
    build_f0_report,
    freeze_learning_frontier_inputs,
)
from benchmarks.g2.learning_frontier.experiment import (
    experiment_config_from_json,
)
from benchmarks.g2.learning_frontier.rollout_catalog import (
    decode_rollout_policy_json,
)
from benchmarks.g2.learning_frontier import sealed_workflow


DEFAULT_ROOT = sealed_workflow.DEFAULT_ROOT


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Freeze raw project evidence, evaluate F0, or execute the fixed "
            "single-use sealed rollout. Frozen-test bytes are never opened by run-f0."
        )
    )
    commands = parser.add_subparsers(dest="command", required=True)

    freeze = commands.add_parser(
        "freeze",
        help="Validate and bind all raw splits plus the numerical F0 policy.",
    )
    _frozen_inputs(freeze, include_receipt=False)
    _sealed_policies(freeze)
    freeze.add_argument(
        "--output",
        default=str(DEFAULT_ROOT / "freeze-receipt.json"),
        help="Write-once freeze receipt path.",
    )

    f0 = commands.add_parser(
        "run-f0",
        help="Train on train, replay validation, and evaluate all frozen F0 gates.",
    )
    _frozen_inputs(f0, include_receipt=True)
    _sealed_policies(f0)
    f0.add_argument(
        "--output",
        default=str(DEFAULT_ROOT / "f0-report.json"),
        help="F0 audit report path.",
    )

    commands.add_parser(
        "prepare-sealed",
        help=(
            "Bind the repository-owned sealed artifacts into one write-once "
            "authority registry. This command accepts no path overrides."
        ),
    )
    commands.add_parser(
        "run-sealed",
        help=(
            "Consume the fixed challenge with the code-bound production harness. "
            "No runner, plugin, registry, or artifact path is accepted."
        ),
    )
    commands.add_parser(
        "evaluate-rollout",
        help=(
            "Verify the durable claim/output/receipt, reveal authority gold, and "
            "write the fixed rollout dossier once."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "freeze":
        return _freeze(args)
    if args.command == "run-f0":
        return _run_f0(args)
    if args.command == "prepare-sealed":
        return _prepare_sealed()
    if args.command == "run-sealed":
        return _run_sealed()
    if args.command == "evaluate-rollout":
        return _evaluate_rollout()
    raise AssertionError(args.command)


def _freeze(args: argparse.Namespace) -> int:
    try:
        receipt = freeze_learning_frontier_inputs(
            dataset_manifest_path=args.dataset_manifest,
            gate_thresholds_path=args.gate_thresholds,
            experiment_config_path=args.experiment_config,
            rollout_policy_path=args.rollout_policy,
            receipt_path=args.output,
        )
    except (LearningFrontierInputError, OSError, TypeError, ValueError) as exc:
        return _print_error(exc)
    print(
        json.dumps(
            {"status": "frozen", "output": str(args.output), **receipt},
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _run_f0(args: argparse.Namespace) -> int:
    try:
        config = experiment_config_from_json(Path(args.experiment_config).read_bytes())
        policy = decode_rollout_policy_json(Path(args.rollout_policy).read_bytes())
        report = build_f0_report(
            dataset_manifest=args.dataset_manifest,
            gate_thresholds=args.gate_thresholds,
            freeze_receipt=args.freeze_receipt,
            config=config,
            rollout_policy=policy,
        )
        _write_json_once(Path(args.output), report)
    except (LearningFrontierInputError, OSError, TypeError, ValueError) as exc:
        return _print_error(exc)
    print(
        json.dumps(
            {
                "status": report["status"],
                "f0_passed": report["f0_passed"],
                "output": str(args.output),
                "reasons": report["reasons"],
            },
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
    )
    if report["status"] == "passed":
        return 0
    return 2 if report["status"] in {"unavailable", "not_evaluated"} else 1


def _prepare_sealed() -> int:
    try:
        registry = sealed_workflow.prepare_sealed_authority()
    except (LearningFrontierInputError, OSError, TypeError, ValueError) as exc:
        return _print_error(exc)
    print(
        json.dumps(
            {"status": "prepared", "registry": registry.as_dict()},
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _run_sealed() -> int:
    try:
        output = sealed_workflow.run_sealed_authority()
    except (LearningFrontierInputError, OSError, TypeError, ValueError) as exc:
        return _print_error(exc)
    print(
        json.dumps(
            {"status": "sealed", "output": output.as_dict()},
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _evaluate_rollout() -> int:
    try:
        evaluation, dossier_sha256 = sealed_workflow.evaluate_sealed_authority()
    except (LearningFrontierInputError, OSError, TypeError, ValueError) as exc:
        return _print_error(exc)
    print(
        json.dumps(
            {
                "status": "passed" if evaluation.sealed_rollout_passed else "failed",
                "sealed_rollout_passed": evaluation.sealed_rollout_passed,
                "output": str(sealed_workflow.SEALED_PATHS.dossier),
                "dossier_sha256": dossier_sha256,
            },
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if evaluation.sealed_rollout_passed else 1


def _frozen_inputs(parser: argparse.ArgumentParser, *, include_receipt: bool) -> None:
    parser.add_argument(
        "--dataset-manifest",
        default=str(DEFAULT_ROOT / "dataset-manifest.json"),
    )
    parser.add_argument(
        "--gate-thresholds",
        default=str(DEFAULT_ROOT / "f0-gates.json"),
    )
    if include_receipt:
        parser.add_argument(
            "--freeze-receipt",
            default=str(DEFAULT_ROOT / "freeze-receipt.json"),
        )


def _sealed_policies(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--experiment-config",
        default=str(DEFAULT_ROOT / "experiment-config.json"),
        help="Complete frozen experiment configuration.",
    )
    parser.add_argument(
        "--rollout-policy",
        default=str(DEFAULT_ROOT / "rollout-policy.json"),
        help="Complete frozen Gate A-E rollout policy.",
    )


def _print_error(exc: BaseException) -> int:
    code = (
        exc.code
        if isinstance(exc, LearningFrontierInputError)
        else "benchmark_input_invalid"
    )
    print(
        json.dumps(
            {"status": "unavailable", "code": code, "message": str(exc)},
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        ),
        file=sys.stderr,
    )
    return 2


def _write_json_once(path: Path, payload: object) -> None:
    encoded = (
        json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
    except FileExistsError as exc:
        raise LearningFrontierInputError(
            "f0_report_conflict",
            f"write-once F0 report path already exists: {path}",
        ) from exc
    except OSError as exc:
        raise LearningFrontierInputError(
            "f0_report_unwritable",
            f"cannot claim F0 report path {path}: {exc}",
        ) from exc
    try:
        with os.fdopen(descriptor, "wb") as stream:
            written = stream.write(encoded)
            if written != len(encoded):
                raise OSError("short write while writing F0 report")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        # The O_EXCL claim remains in place so an uncertain/partial write can
        # never be retried as a different report.
        raise LearningFrontierInputError(
            "f0_report_unwritable",
            f"cannot durably write F0 report {path}: {exc}",
        ) from exc


if __name__ == "__main__":
    raise SystemExit(main())

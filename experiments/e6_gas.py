"""E6: measure TrustRep operation gas and route-verification alternatives on Anvil."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence

from experiments.common import ExperimentResult, collect_latency_fields, distribution, load_json, sha256_file, transaction_end_to_end_latency_ms
from experiments.contract_runtime import calldata_bytes, deploy_contract, local_deployment
from offchain.client.cast_backend import CastBackend, TransactionResult
from offchain.pathfinder import RoutePath, encode_canonical_witness


def run(repository, config: Mapping[str, object]) -> ExperimentResult:
    max_hops = int(config.get("max_hops", 6))
    max_paths = int(config.get("max_paths", 4))
    max_unique_edges = int(config.get("max_unique_edges", max_hops * max_paths))
    port = int(config.get("port", 8650))
    route_amount = int(config.get("route_amount", 10))
    gas_budget = int(config.get("transaction_gas_budget", 10_000_000))
    feedback_timeout = int(config.get("feedback_timeout", 3_600))
    profile_gas = bool(config.get("profile_gas", False))
    comparison_k = _comparison_values(config.get("comparison_k_max"), (1, 4), max_paths)
    comparison_h = _comparison_values(config.get("comparison_h_max"), (4, 8), max_hops)
    sweep_h = tuple(sorted(set(comparison_h) | {max_hops}))
    methods = _aggregation_methods(config.get("aggregation_methods"))
    production_method = methods[0]
    baseline_enabled = bool(config.get("baseline_enabled", True))
    baseline_token_amount = int(config.get("baseline_token_amount", route_amount))
    baseline_native_amount_wei = int(config.get("baseline_native_amount_wei", 1))
    baseline_escrow_timeout = int(config.get("baseline_escrow_timeout", 2))
    if baseline_token_amount <= 0 or baseline_native_amount_wei <= 0 or baseline_escrow_timeout <= 0:
        raise ValueError("E6 baseline amounts and escrow timeout must be positive")
    rows: list[dict[str, object]] = []
    representative: dict[str, dict[str, object]] = {}
    for method_index, method in enumerate(methods):
        with local_deployment(repository, port=port + method_index, feedback_timeout=feedback_timeout, max_hops=max_hops, max_paths=max_paths, max_unique_edges=max_unique_edges, gas_limit=gas_budget) as deployment:
            backend = deployment.backend
            owner = deployment.accounts[0]
            counterparty = deployment.accounts[1]
            _require(backend.approve(owner[1], (1 << 256) - 1))
            if method == production_method:
                representative["deployment"] = {"gas_used": deployment.deployment_gas}
                _agent, register_result = backend.register(owner[1], "e6://representative")
                representative["register"] = _gas(register_result, deployment.rpc)
                representative.update(_seed_payment_cases(backend, owner, counterparty, route_amount, deployment.rpc))

            rows.extend(_measure_routes(backend, owner[1], method, max_hops, max_paths, sweep_h, comparison_k, route_amount, deployment.rpc, profile_gas))

            if method == production_method:
                representative.update(_feedback_score_cases(backend, owner[1], route_amount, deployment.rpc, production_method))
                timeout_paths, _setup = _build_paths(backend, owner[1], 1, 1, route_amount, overlap=False)
                timeout_tx = _require(_submit_route(backend, owner[1], production_method, timeout_paths, route_amount))
                backend.increase_time(feedback_timeout + 1)
                timeout_witness = encode_canonical_witness(timeout_paths).load_witness_bytes()
                representative["sender_timeout_resolution"] = _gas(_require(backend.resolve(owner[1], _reference(timeout_tx), "sender", timeout_witness)), deployment.rpc)
                representative["receiver_timeout_resolution"] = _gas(_require(backend.resolve(owner[1], _reference(timeout_tx), "receiver")), deployment.rpc)

                oversize_paths = tuple(RoutePath(timeout_paths[0].nodes, 1) for _index in range(max_paths + 1))
                oversized = _submit_route(backend, owner[1], production_method, oversize_paths, max_paths + 1)
                if oversized.status:
                    raise RuntimeError("oversized route unexpectedly succeeded")
                representative["oversized_route_rejection"] = _gas(oversized, deployment.rpc)

    pre_gas123_rows, pre_gas123_operations, pre_gas123_metadata = _load_pre_gas123_baseline(
        repository,
        config.get("pre_gas123_baseline"),
        max_hops,
        max_paths,
        max_unique_edges,
        comparison_k,
        sweep_h,
    )
    rows.extend(pre_gas123_rows)
    historical_methods = ("baseline-quadratic", "baseline-canonical") if pre_gas123_rows else ()
    reported_methods = (*historical_methods, *methods)

    baseline_rows = _measure_baselines(
        repository,
        port + len(methods) + 1,
        max_hops,
        max_paths,
        max_unique_edges,
        gas_budget,
        baseline_token_amount,
        baseline_native_amount_wei,
        baseline_escrow_timeout,
    ) if baseline_enabled else []

    maximum_witness = next((row for row in rows if row["aggregation"] == production_method and row["case"] == "unique" and int(row["hops_per_path"]) == max_hops and int(row["path_count"]) == max_paths), None)
    aggregation_summaries = {
        method: {
            "route_measurements": sum(1 for row in rows if row["aggregation"] == method),
            "successful_route_measurements": sum(1 for row in rows if row["aggregation"] == method and bool(row["status"])),
            "failed_route_measurements": sum(1 for row in rows if row["aggregation"] == method and not bool(row["status"])),
            "route_gas": distribution(int(row["gas_used"]) for row in rows if row["aggregation"] == method),
            "successful_route_gas": distribution(int(row["gas_used"]) for row in rows if row["aggregation"] == method and bool(row["status"])),
            "calldata_bytes": distribution(int(row["calldata_bytes"]) for row in rows if row["aggregation"] == method),
        }
        for method in reported_methods
    }
    phase_names = (
        "headers",
        "route_validation",
        "receipt_storage",
        "edge_updates_and_receipt_loads",
        "token_transfer",
        "admission_event",
    )
    phase_gas_summaries = {
        method: {
            phase: distribution(
                int(row["gas_profile"]["phase_gas"][phase])
                for row in rows
                if row["aggregation"] == method
                and bool(row["status"])
                and isinstance(row.get("gas_profile"), Mapping)
                and isinstance(row["gas_profile"].get("phase_gas"), Mapping)
                and phase in row["gas_profile"]["phase_gas"]
            )
            for phase in phase_names
        }
        for method in methods
    }
    baseline_summaries = _baseline_summaries(baseline_rows)
    normalized_route_costs = _normalized_route_costs(rows, baseline_rows)
    summary = {
        "route_measurements": len(rows),
        "max_hops": max_hops,
        "max_paths": max_paths,
        "max_unique_edges": max_unique_edges,
        "feedback_timeout": feedback_timeout,
        "comparison_k_max": list(comparison_k),
        "comparison_h_max": list(comparison_h),
        "aggregation_methods": list(methods),
        "reported_methods": list(reported_methods),
        "production_method": production_method,
        "aggregation_summaries": aggregation_summaries,
        "phase_gas_summaries": phase_gas_summaries,
        "phase_profile_enabled": profile_gas,
        "baseline_enabled": baseline_enabled,
        "baseline_token_amount": baseline_token_amount,
        "baseline_native_amount_wei": baseline_native_amount_wei,
        "baseline_escrow_timeout": baseline_escrow_timeout,
        "baseline_summaries": baseline_summaries,
        "pre_gas123_baseline": pre_gas123_metadata,
        "pre_gas123_representative_operations": pre_gas123_operations,
        "normalized_route_costs": normalized_route_costs,
        "maximum_measured_route_gas": max((int(row["gas_used"]) for row in rows), default=0),
        "maximum_successful_route_gas": max((int(row["gas_used"]) for row in rows if bool(row["status"])), default=0),
        "successful_route_measurements": sum(1 for row in rows if bool(row["status"])),
        "failed_route_measurements": sum(1 for row in rows if not bool(row["status"])),
        "transaction_gas_budget": gas_budget,
        "maximum_configured_witness": maximum_witness,
        "maximum_configured_witness_within_budget": bool(maximum_witness and bool(maximum_witness["status"]) and int(maximum_witness["gas_used"]) <= gas_budget),
        "route_gas": distribution(int(row["gas_used"]) for row in rows),
        "successful_route_gas": distribution(int(row["gas_used"]) for row in rows if bool(row["status"])),
        "end_to_end_latency_ms": distribution(collect_latency_fields({"route_rows": rows, "operations": representative})),
        "latency_definition": "RPC request start through receipt finalization; includes client/RPC submission and local Anvil mining time.",
        "representative_operations": representative,
        "note": "The matched primary E6 comparison runs canonical-commit, canonical-store, and quadratic-store from the same TrustRoot-enabled TrustRep bytecode on fresh Anvil deployments with identical route shapes, bounds, edge state, packed typed receipt metadata, token-transfer state, and event path. Canonical-store uses the same canonical Solidity tuple witness as canonical-commit but persists each unique load as one packed uint64,uint64,uint128 storage word and resolves from that table. Quadratic-store uses the same stored-load lifecycle while reconstructing aggregate loads in O(LU) time. The store baselines retain a zero-valued RouteCommitted event solely to match event gas, while their resolution ignores witness bytes. Current gas is receipt gas from uninstrumented route transactions under the same compiler, gas limit, and pre-state conventions. TrustRoot setup and receipt cleanup transactions are excluded from route-admission gas. The archived gas-baseline-v1 rows remain loadable only for provenance and are marked unmatched to the current TrustRoot semantics. GAS-0 baselines include a native EOA transfer, direct MockERC20 transfer and transferFrom states, and a minimal deadline-receipt ERC20 payment without trust routing. Failed rows are reported as rejected rather than successful gas measurements.",
    }
    return ExperimentResult({"route_rows": rows, "operations": representative, "pre_gas123_operations": pre_gas123_operations, "baseline_rows": baseline_rows}, summary)


def _load_pre_gas123_baseline(
    repository: Path,
    raw_config: object,
    max_hops: int,
    max_paths: int,
    max_unique_edges: int,
    comparison_k: Sequence[int],
    sweep_h: Sequence[int],
) -> tuple[list[dict[str, object]], dict[str, object], dict[str, object]]:
    if raw_config is None or raw_config is False:
        return [], {}, {"enabled": False}
    if raw_config is True:
        config: Mapping[str, object] = {}
    elif isinstance(raw_config, Mapping):
        config = raw_config
    else:
        raise ValueError("pre_gas123_baseline must be a boolean or object")
    if not bool(config.get("enabled", True)):
        return [], {}, {"enabled": False}

    directory = repository / str(config.get("directory", "experiments/baselines/gas-v1/e6"))
    raw_path = directory / "raw.json"
    summary_path = directory / "summary.json"
    archived_raw = load_json(raw_path)
    archived_summary = load_json(summary_path)
    if not isinstance(archived_raw, Mapping) or not isinstance(archived_summary, Mapping):
        raise ValueError("pre-GAS-1/2/3 baseline files must contain JSON objects")
    expected_settings = {
        "max_hops": max_hops,
        "max_paths": max_paths,
        "max_unique_edges": max_unique_edges,
        "comparison_k_max": list(comparison_k),
        "comparison_h_max": list(sweep_h),
    }
    mismatches = {
        key: (archived_summary.get(key), expected)
        for key, expected in expected_settings.items()
        if archived_summary.get(key) != expected
    }
    if mismatches:
        details = ", ".join(
            f"{key}: archived={actual!r}, current={expected!r}"
            for key, (actual, expected) in mismatches.items()
        )
        raise ValueError(
            "pre-GAS-1/2/3 baseline requires identical E6 route bounds; " + details
        )

    archived_rows = archived_raw.get("route_rows")
    if not isinstance(archived_rows, list):
        raise ValueError("pre-GAS-1/2/3 baseline has no route_rows")
    rows: list[dict[str, object]] = []
    baseline_names = {
        "quadratic": "baseline-quadratic",
        "canonical": "baseline-canonical",
    }
    for archived in archived_rows:
        if not isinstance(archived, Mapping) or archived.get("aggregation") not in baseline_names:
            continue
        row = dict(archived)
        row["aggregation"] = baseline_names[str(archived["aggregation"])]
        row["baseline_source"] = "gas-baseline-v1"
        row["protocol_matched_to_seedpay"] = False
        row["end_to_end_latency_ms"] = None
        row["gas_profile"] = None
        row["profile_gas_used"] = None
        row["profile_status"] = None
        rows.append(row)

    expected_shapes = {
        *(('hop-scaling', hops, path_count) for hops in _doubling_values(max_hops) for path_count in comparison_k),
        *((case, hops, path_count) for hops in sweep_h for path_count in _doubling_values(max_paths) for case in ("unique", "overlap")),
    }
    for method in baseline_names.values():
        method_rows = [row for row in rows if row["aggregation"] == method]
        actual_shapes = {
            (str(row["case"]), int(row["hops_per_path"]), int(row["path_count"]))
            for row in method_rows
        }
        if actual_shapes != expected_shapes or len(method_rows) != len(expected_shapes):
            raise ValueError(f"pre-GAS-1/2/3 {method} does not contain exactly the current route shapes")

    archived_operations = archived_raw.get("operations", {})
    operations = dict(archived_operations) if isinstance(archived_operations, Mapping) else {}
    for operation in operations.values():
        if isinstance(operation, dict):
            operation.pop("end_to_end_latency_ms", None)
    metadata = {
        "enabled": True,
        "label": "Pre-GAS-1/2/3 canonical and quadratic baselines",
        "source": str(directory.relative_to(repository)),
        "tag": str(config.get("tag", "gas-baseline-v1")),
        "route_rows": len(rows),
        "raw_sha256": sha256_file(raw_path),
        "summary_sha256": sha256_file(summary_path),
        "latency_compared": False,
        "protocol_revision": "pre-seedpay",
        "protocol_matched_to_current": False,
        "publication_status": "must be regenerated against the seed-payment state machine",
    }
    return rows, operations, metadata


def _measure_baselines(
    repository,
    port: int,
    max_hops: int,
    max_paths: int,
    max_unique_edges: int,
    gas_budget: int,
    token_amount: int,
    native_amount_wei: int,
    escrow_timeout: int,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    with local_deployment(
        repository,
        port=port,
        feedback_timeout=escrow_timeout,
        max_hops=max_hops,
        max_paths=max_paths,
        max_unique_edges=max_unique_edges,
        gas_limit=gas_budget,
    ) as deployment:
        backend = deployment.backend
        owner, funded_recipient, _third_account = deployment.accounts[:3]
        fresh_recipient_a = "0x0000000000000000000000000000000000000101"
        fresh_recipient_b = "0x0000000000000000000000000000000000000102"
        fresh_recipient_c = "0x0000000000000000000000000000000000000103"

        native = _require(backend.transfer_native(owner[1], funded_recipient[0], native_amount_wei))
        rows.append(_baseline_row("native_transfer", "eoa-transfer", native, deployment.rpc, native_amount_wei, "wei", "pre-funded EOA", "not-applicable"))

        token_zero = _require(backend.transfer_asset(owner[1], fresh_recipient_a, token_amount))
        rows.append(_baseline_row("erc20_transfer", "transfer-zero-balance", token_zero, deployment.rpc, token_amount, "token-units", "zero recipient balance", "not-applicable"))
        token_nonzero = _require(backend.transfer_asset(owner[1], fresh_recipient_a, token_amount))
        rows.append(_baseline_row("erc20_transfer", "transfer-nonzero-balance", token_nonzero, deployment.rpc, token_amount, "token-units", "nonzero recipient balance", "not-applicable"))

        _require(backend.approve(owner[1], (1 << 256) - 1, spender=owner[0]))
        transfer_from_zero = _require(backend.transfer_from_asset(owner[1], owner[0], fresh_recipient_b, token_amount))
        rows.append(_baseline_row("erc20_transfer_from", "transferFrom-zero-balance-unlimited-allowance", transfer_from_zero, deployment.rpc, token_amount, "token-units", "zero recipient balance", "unlimited allowance"))
        _require(backend.approve(owner[1], token_amount * 2, spender=owner[0]))
        transfer_from_finite = _require(backend.transfer_from_asset(owner[1], owner[0], fresh_recipient_b, token_amount))
        rows.append(_baseline_row("erc20_transfer_from", "transferFrom-nonzero-balance-decrementing-allowance", transfer_from_finite, deployment.rpc, token_amount, "token-units", "nonzero recipient balance", "finite nonzero allowance"))

        escrow = deploy_contract(
            repository,
            deployment.backend.rpc_url,
            owner[1],
            "contracts/src/EscrowBaseline.sol:EscrowBaseline",
            [deployment.asset_token],
        )
        escrow_address = escrow["address"]
        _require(backend.approve(owner[1], (1 << 256) - 1, spender=escrow_address))
        escrow_receipt_id = backend.call_uint_contract(escrow_address, "nextReceiptId()(uint256)")
        escrow_pay = _require(
            backend.send_contract(
                owner[1],
                escrow_address,
                "pay(address,uint256,uint256)",
                [fresh_recipient_c, str(token_amount), str(escrow_timeout)],
                "escrow_pay",
            )
        )
        rows.append(_baseline_row("escrow_payment", "deadline-receipt-payment", escrow_pay, deployment.rpc, token_amount, "token-units", "zero recipient balance", "unlimited escrow allowance"))
        backend.increase_time(escrow_timeout + 1)
        escrow_finalize = _require(
            backend.send_contract(
                owner[1],
                escrow_address,
                "finalize(uint256)",
                [str(escrow_receipt_id)],
                "escrow_finalize",
            )
        )
        rows.append(_baseline_row("escrow_payment", "deadline-receipt-finalization", escrow_finalize, deployment.rpc, token_amount, "token-units", "unchanged", "unchanged"))
    return rows


def _baseline_row(
    group: str,
    variant: str,
    result: TransactionResult,
    rpc,
    amount: int,
    unit: str,
    balance_state: str,
    allowance_state: str,
) -> dict[str, object]:
    return {
        "baseline_group": group,
        "variant": variant,
        "operation": result.operation,
        "amount": amount,
        "amount_unit": unit,
        "balance_state": balance_state,
        "allowance_state": allowance_state,
        "gas_used": result.gas_used,
        "status": result.status,
        "wasted_gas": result.wasted_gas,
        "calldata_bytes": calldata_bytes(rpc, result.transaction_hash),
        "revert_cause": result.revert_cause,
        "end_to_end_latency_ms": transaction_end_to_end_latency_ms(result),
    }


def _baseline_summaries(rows: Sequence[Mapping[str, object]]) -> dict[str, object]:
    references = {
        "native_transfer": "eoa-transfer",
        "erc20_transfer": "transfer-zero-balance",
        "erc20_transfer_from": "transferFrom-zero-balance-unlimited-allowance",
        "escrow_payment": "deadline-receipt-payment",
    }
    summaries: dict[str, object] = {}
    for group in dict.fromkeys(str(row["baseline_group"]) for row in rows):
        selected = [row for row in rows if str(row["baseline_group"]) == group]
        variants = {
            str(row["variant"]): {
                "gas_used": int(row["gas_used"]),
                "calldata_bytes": int(row["calldata_bytes"]),
                "status": bool(row["status"]),
                "balance_state": row["balance_state"],
                "allowance_state": row["allowance_state"],
            }
            for row in selected
        }
        reference_variant = references.get(group)
        reference = next((row for row in selected if row["variant"] == reference_variant and bool(row["status"])), None)
        summaries[group] = {
            "measurements": len(selected),
            "successful_measurements": sum(1 for row in selected if bool(row["status"])),
            "gas_used": distribution(int(row["gas_used"]) for row in selected if bool(row["status"])),
            "calldata_bytes": distribution(int(row["calldata_bytes"]) for row in selected if bool(row["status"])),
            "variants": variants,
            "reference_variant": reference_variant,
            "reference_gas_used": int(reference["gas_used"]) if reference is not None else 0,
        }
    return summaries


def _normalized_route_costs(rows: Sequence[Mapping[str, object]], baseline_rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    references = {
        "native_transfer": _reference_gas(baseline_rows, "native_transfer", "eoa-transfer"),
        "erc20_transfer": _reference_gas(baseline_rows, "erc20_transfer", "transfer-zero-balance"),
        "erc20_transfer_from": _reference_gas(baseline_rows, "erc20_transfer_from", "transferFrom-zero-balance-unlimited-allowance"),
        "escrow_payment": _reference_gas(baseline_rows, "escrow_payment", "deadline-receipt-payment"),
    }
    normalized: list[dict[str, object]] = []
    for row in rows:
        if not bool(row["status"]):
            continue
        gas = int(row["gas_used"])
        unique_edges = int(row["unique_edges"])
        normalized.append({
            "aggregation": row["aggregation"],
            "case": row["case"],
            "hops_per_path": int(row["hops_per_path"]),
            "path_count": int(row["path_count"]),
            "edge_occurrences": int(row["edge_occurrences"]),
            "unique_edges": unique_edges,
            "gas_used": gas,
            "gas_per_unique_edge": gas / unique_edges if unique_edges else 0.0,
            "calldata_bytes": int(row["calldata_bytes"]),
            "relative_to": {name: gas / reference if reference else 0.0 for name, reference in references.items()},
        })
    return normalized


def _reference_gas(rows: Sequence[Mapping[str, object]], group: str, variant: str) -> int:
    for row in rows:
        if row["baseline_group"] == group and row["variant"] == variant and bool(row["status"]):
            return int(row["gas_used"])
    return 0


def _comparison_values(raw: object, defaults: tuple[int, ...], maximum: int) -> tuple[int, ...]:
    if raw is None:
        requested = defaults
    elif isinstance(raw, (list, tuple)):
        requested = tuple(int(value) for value in raw)
    else:
        raise ValueError("E6 comparison bounds must be arrays")
    values = sorted({value for value in requested if 1 <= value <= maximum})
    return tuple(values or (maximum,))


def _aggregation_methods(raw: object) -> tuple[str, ...]:
    if raw is None:
        requested = ("canonical-commit",)
    elif isinstance(raw, (list, tuple)):
        requested = tuple(str(value).lower() for value in raw)
    else:
        raise ValueError("aggregation_methods must be an array")
    methods = tuple(dict.fromkeys(requested))
    allowed = {
        "compact",
        "canonical",
        "canonical-commit",
        "canonical-store",
        "packed",
        "quadratic",
        "quadratic-store",
    }
    if not methods or any(method not in allowed for method in methods):
        raise ValueError("aggregation_methods contains an unknown route-admission mechanism")
    return methods


def _measure_routes(backend: CastBackend, owner_key: str, method: str, max_hops: int, max_paths: int, sweep_h: Sequence[int], comparison_k: Sequence[int], amount: int, rpc, profile_gas: bool) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for hops in _doubling_values(max_hops):
        for path_count in comparison_k:
            paths, _setup = _build_paths(backend, owner_key, hops, path_count, amount, overlap=False)
            result = _submit_route(backend, owner_key, method, paths, amount * path_count)
            if result.status:
                _close_neutral(backend, owner_key, result.event_reference_id, paths)
            profile_result = _profile_route(backend, owner_key, method, paths, amount * path_count, profile_gas) if result.status else None
            rows.append(_route_row("hop-scaling", hops, path_count, paths, result, profile_result, rpc, method))
            if result.status:
                if profile_result is not None and profile_result.status:
                    _close_neutral(backend, owner_key, profile_result.event_reference_id, paths)

    for hops in sweep_h:
        for path_count in _doubling_values(max_paths):
            for overlap in (False, True):
                paths, _setup = _build_paths(backend, owner_key, hops, path_count, amount, overlap=overlap)
                total = amount * path_count
                result = _submit_route(backend, owner_key, method, paths, total)
                if result.status:
                    _close_neutral(backend, owner_key, result.event_reference_id, paths)
                profile_result = _profile_route(backend, owner_key, method, paths, total, profile_gas) if result.status else None
                rows.append(_route_row("overlap" if overlap else "unique", hops, path_count, paths, result, profile_result, rpc, method))
                if result.status:
                    if profile_result is not None and profile_result.status:
                        _close_neutral(backend, owner_key, profile_result.event_reference_id, paths)
    return rows


def _submit_route(backend: CastBackend, owner_key: str, method: str, paths: Sequence[RoutePath], amount: int) -> TransactionResult:
    if sum(path.amount for path in paths) != amount:
        raise ValueError("route amount must equal the sum of path amounts")
    source, target = paths[0].nodes[0], paths[0].nodes[-1]
    if method == "compact":
        witness = encode_canonical_witness(paths)
        return backend.transact(owner_key, source, target, amount, paths, witness)
    if method in {"canonical", "canonical-commit"}:
        witness = encode_canonical_witness(paths)
        return backend.transact_canonical(owner_key, source, target, amount, paths, witness)
    if method == "canonical-store":
        witness = encode_canonical_witness(paths)
        return backend.transact_canonical_store(owner_key, source, target, amount, paths, witness)
    if method == "packed":
        witness = encode_canonical_witness(paths)
        return backend.transact_packed(owner_key, source, target, amount, paths, witness)
    if method == "quadratic-store":
        return backend.transact_quadratic_store(owner_key, source, target, amount, paths)
    return backend.transact_quadratic(owner_key, source, target, amount, paths)


def _profile_route(backend: CastBackend, owner_key: str, method: str, paths: Sequence[RoutePath], amount: int, enabled: bool) -> TransactionResult | None:
    if not enabled:
        return None
    if method in {"compact", "packed"}:
        return None
    source, target = paths[0].nodes[0], paths[0].nodes[-1]
    if method in {"canonical", "canonical-commit"}:
        return backend.transact_profiled(owner_key, source, target, amount, paths, encode_canonical_witness(paths))
    return backend.transact_quadratic_profiled(owner_key, source, target, amount, paths)


def _doubling_values(maximum: int) -> tuple[int, ...]:
    if maximum < 1:
        raise ValueError("maximum witness bound must be positive")
    values: list[int] = []
    value = 1
    while value < maximum:
        values.append(value)
        value *= 2
    values.append(maximum)
    return tuple(values)


def _build_paths(backend: CastBackend, owner_key: str, hops: int, path_count: int, amount: int, *, overlap: bool) -> tuple[tuple[RoutePath, ...], list[TransactionResult]]:
    source, result = backend.register(owner_key, "e6://source")
    _require(result)
    target, result = backend.register(owner_key, "e6://target")
    _require(result)
    trust_root, result = backend.register(owner_key, "e6://trust-root")
    _require(result)
    setup: list[TransactionResult] = []
    paths: list[RoutePath] = []
    shared_nodes: tuple[int, ...] | None = None
    for path_index in range(path_count):
        if overlap and shared_nodes is not None:
            nodes = shared_nodes
        else:
            intermediates: list[int] = []
            for _index in range(max(0, hops - 1)):
                agent, registered = backend.register(owner_key, "e6://intermediate")
                _require(registered)
                intermediates.append(agent)
            nodes = (source, *intermediates, target)
            providers = [right for _left, right in zip(nodes, nodes[1:])]
            capacity = amount * (path_count if overlap else 1)
            setup.append(
                _require(
                    backend.initialize_trust_roots(
                        owner_key,
                        [trust_root] * len(providers),
                        providers,
                        [capacity] * len(providers),
                    )
                )
            )
            for left, right in zip(nodes, nodes[1:]):
                seed = _require(backend.seed_pay(owner_key, left, trust_root, right, capacity))
                setup.append(seed)
                setup.append(_require(backend.feedback(owner_key, _reference(seed), "sender", "positive")))
            if overlap:
                shared_nodes = nodes
        paths.append(RoutePath(tuple(nodes), amount))
    return tuple(paths), setup


def _seed_payment_cases(backend: CastBackend, sender_account: tuple[str, str], receiver_account: tuple[str, str], amount: int, rpc) -> dict[str, dict[str, object]]:
    if sender_account[0].lower() == receiver_account[0].lower():
        raise ValueError("E6 seed-payment gas requires distinct sender and receiver owners")
    sender, result = backend.register(sender_account[1], "e6://seed-sender")
    _require(result)
    receiver, result = backend.register(receiver_account[1], "e6://seed-receiver")
    _require(result)
    trust_root, result = backend.register(sender_account[1], "e6://seed-trust-root")
    _require(result)
    _require(
        backend.initialize_trust_roots(
            sender_account[1], [trust_root], [receiver], [amount]
        )
    )
    receiver_balance_before = backend.asset_balance(receiver_account[0])
    seed = _require(backend.seed_pay(sender_account[1], sender, trust_root, receiver, amount))
    receiver_balance_delta = backend.asset_balance(receiver_account[0]) - receiver_balance_before
    if receiver_balance_delta != amount:
        raise RuntimeError("seed payment did not transfer the configured amount to the receiver owner")
    activation = _require(backend.feedback(sender_account[1], _reference(seed), "sender", "positive"))
    _require(backend.feedback(receiver_account[1], _reference(seed), "receiver", "neutral"))
    provider, result = backend.register(receiver_account[1], "e6://joined-provider")
    _require(result)
    _require(backend.transfer_asset(sender_account[1], receiver_account[0], amount))
    _require(backend.approve(receiver_account[1], amount))
    join_budget = _require(backend.add_provider_join_budget(sender_account[1], trust_root, amount))
    provider_join = _require(backend.join_provider(receiver_account[1], provider, trust_root, amount))
    seed_gas = _gas(seed, rpc)
    seed_gas.update({"distinct_owners": True, "receiver_balance_delta": receiver_balance_delta})
    return {
        "seed_payment_admission": seed_gas,
        "seed_activation_feedback": _gas(activation, rpc),
        "provider_join_budget_authorization": _gas(join_budget, rpc),
        "provider_join": _gas(provider_join, rpc),
    }


def _route_row(case: str, hops: int, path_count: int, paths: Sequence[RoutePath], result: TransactionResult, profile_result: TransactionResult | None, rpc, aggregation: str) -> dict[str, object]:
    unique_edges = {edge for path in paths for edge in zip(path.nodes, path.nodes[1:])}
    return {
        "case": case,
        "aggregation": aggregation,
        "hops_per_path": hops,
        "path_count": path_count,
        "edge_occurrences": hops * path_count,
        "unique_edges": len(unique_edges),
        "calldata_bytes": calldata_bytes(rpc, result.transaction_hash),
        "gas_profile": profile_result.gas_profile if profile_result is not None else None,
        "profile_status": profile_result.status if profile_result is not None else None,
        "profile_gas_used": profile_result.gas_used if profile_result is not None else None,
        "gas_used": result.gas_used,
        "status": result.status,
        "revert_cause": result.revert_cause,
        "end_to_end_latency_ms": transaction_end_to_end_latency_ms(result),
    }


def _close_neutral(backend: CastBackend, owner_key: str, transaction_id: int | None, paths: Sequence[RoutePath]) -> tuple[TransactionResult, TransactionResult]:
    reference = int(transaction_id or 0)
    if reference <= 0:
        raise RuntimeError("admitted transaction emitted no ID")
    load_witness = encode_canonical_witness(paths).load_witness_bytes()
    sender = _require(backend.feedback(owner_key, reference, "sender", "neutral", load_witness))
    receiver = _require(backend.feedback(owner_key, reference, "receiver", "neutral"))
    return sender, receiver


def _feedback_score_cases(backend: CastBackend, owner_key: str, amount: int, rpc, method: str) -> dict[str, dict[str, object]]:
    output: dict[str, dict[str, object]] = {}
    for role, score in (("sender", "positive"), ("sender", "neutral"), ("sender", "negative"), ("receiver", "positive"), ("receiver", "neutral"), ("receiver", "negative")):
        paths, _setup = _build_paths(backend, owner_key, 1, 1, amount, overlap=False)
        source, target = paths[0].nodes
        if role == "receiver" and score == "negative":
            reverse_root, reverse_root_result = backend.register(owner_key, "e6://reverse-root")
            _require(reverse_root_result)
            _require(
                backend.initialize_trust_roots(owner_key, [reverse_root], [source], [amount])
            )
            reverse_seed = _require(backend.seed_pay(owner_key, target, reverse_root, source, amount))
            _require(backend.feedback(owner_key, _reference(reverse_seed), "sender", "positive"))
        admission = _require(_submit_route(backend, owner_key, method, paths, amount))
        transaction_id = _reference(admission)
        load_witness = encode_canonical_witness(paths).load_witness_bytes()
        measured = _require(backend.feedback(owner_key, transaction_id, role, score, load_witness if role == "sender" else None))
        output[f"{role}_feedback_{score}"] = _gas(measured, rpc)
        other_role = "receiver" if role == "sender" else "sender"
        _require(backend.feedback(owner_key, transaction_id, other_role, "neutral", load_witness if other_role == "sender" else None))
    return output


def _reference(result: TransactionResult) -> int:
    if result.event_reference_id is None:
        raise RuntimeError("transaction emitted no reference ID")
    return result.event_reference_id


def _gas(result: TransactionResult, rpc) -> dict[str, object]:
    return {"gas_used": result.gas_used, "calldata_bytes": calldata_bytes(rpc, result.transaction_hash), "status": result.status, "wasted_gas": result.wasted_gas, "end_to_end_latency_ms": transaction_end_to_end_latency_ms(result)}


def _require(result: TransactionResult) -> TransactionResult:
    if not result.status:
        raise RuntimeError(f"{result.operation} failed: {result.revert_cause}")
    return result

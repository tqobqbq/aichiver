"""Conservative static semantic checks for Site-AI candidate code.

The checks in this module deliberately recognize only closed, high-confidence
AST shapes.  They never report source text, SQL, literal values, or runtime
data.  Callers receive only a stable rule, package-relative path, and line
number.

Position coordinates inside a digest are not independently rejected: without
a closed flow proving cross-position content-repeat classification, the same
shape is valid for request, cache, and checkpoint identity.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
import re

from pglast import ast as pg_ast
from pglast import parse_sql
from pglast.parser import ParseError

_PAGINATION_BATCH_RULE = "pagination_ordinal_times_current_batch"
_BROAD_CAPABILITY_CATCH_RULE = "capability_under_broad_exception_catch"
_UNREACHABLE_ALL_FAILED_RULE = "unreachable_all_failed_guard"
_LITERAL_PLAN_ID_RULE = "literal_plan_id_in_scheduler_request"
_TRIAL_LITERAL_ARCHIVE_ID_RULE = "trial_literal_archive_identity"
_UNSUPPORTED_CTX_DB_METHOD_RULE = "unsupported_ctx_db_method"
_UNSUPPORTED_HELPER_RESPONSE_MEMBER_RULE = "unsupported_helper_response_member"
_SUCCESS_STATUS_FALLBACK_RULE = "successful_status_missing_fallback"
_LITERAL_APEX_DOMAIN_ID_RULE = "literal_apex_domain_identity"
_UNSUPPORTED_CTX_DB_METHODS = frozenset({"commit", "cursor", "rollback"})
_HELPER_RESPONSE_INVALID_FIELDS = frozenset(
    {
        "body_bytes",
        "body_text",
        "fetched_at",
        "get",
        "http_status",
        "text",
    }
)
_RUNTIME_DB = "database_client"
_RUNTIME_HELPER_RESULT = "helper_response"
_RUNTIME_ARCHIVE_RESULT = "archive_mapping"
_RUNTIME_APEX_DOMAIN_ID = "apex_domain_id"
_RUNTIME_OPAQUE_SCOPE_NAMES = frozenset(
    {
        "__builtins__",
        "__import__",
        "builtins",
        "eval",
        "exec",
        "globals",
        "locals",
        "setattr",
        "vars",
    }
)
_ARCHIVE_ID_COLUMNS = frozenset(
    {
        "artifact_id",
        "capture_id",
        "request_artifact_id",
        "response_artifact_id",
    }
)
_SQL_PARAMETER_SENTINEL_PREFIX = "wa_semantic_parameter_"
_TRIAL_CALL_FRAME_LIMIT = 4_096
_POSITIONAL_SQL_PARAMETER = re.compile(r"^wa_semantic_parameter_p_(\d+)$")
_NAMED_SQL_PARAMETER = re.compile(r"^wa_semantic_parameter_n_([0-9a-f]+)$")
_SCHEDULER_REQUEST_KEYS = frozenset(
    {
        "kind",
        "entrypoint",
        "plan_id",
        "apex_domain_id",
        "apex_hostname",
        "budget",
    }
)
_ORDERING_COMPARISONS = (
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
)
_BROAD_EXCEPTION_NAMES = frozenset({"BaseException", "Exception", "RuntimeError"})
_CAPABILITY_NAMESPACES = frozenset({"browser", "db", "http"})
_DIRECT_CAPABILITIES = frozenset(
    {"archive_capture", "ensure_crawl_plan", "store_artifact", "submit_url"}
)
_DYNAMIC_SCOPE_NAMES = frozenset(
    {
        "__builtins__",
        "__import__",
        "builtins",
        "eval",
        "exec",
        "getattr",
        "globals",
        "locals",
        "setattr",
        "vars",
    }
)
_DYNAMIC_SCOPE_ATTRIBUTES = _DYNAMIC_SCOPE_NAMES | frozenset(
    {
        "__dict__",
        "__getattribute__",
        "_getframe",
        "currentframe",
        "f_globals",
        "f_locals",
        "setprofile",
        "settrace",
    }
)


@dataclass(frozen=True, slots=True)
class SemanticValidationIssue:
    """One source-free semantic validation finding."""

    rule: str
    path: str
    line: int

    def render(self) -> str:
        return f"rule={self.rule} path={self.path} line={self.line}"


def first_semantic_validation_issue(
    parsed: Mapping[str, ast.Module],
) -> SemanticValidationIssue | None:
    """Return the first deterministic high-confidence semantic issue."""

    trial_archive_identity = _trial_literal_archive_identity_issue(parsed)
    if trial_archive_identity is not None:
        return trial_archive_identity
    for path in sorted(parsed):
        tree = parsed[path]
        runtime_api = _runtime_api_issue(tree, path)
        if runtime_api is not None:
            return runtime_api
        pagination = _pagination_batch_issue(tree, path)
        if pagination is not None:
            return pagination
        capability = _BroadCatchCapabilityVisitor(path).find(tree)
        if capability is not None:
            return capability
        all_failed = _unreachable_all_failed_issue(tree, path)
        if all_failed is not None:
            return all_failed
        literal_plan_id = _literal_scheduler_plan_id_issue(tree, path)
        if literal_plan_id is not None:
            return literal_plan_id
    return None


@dataclass(frozen=True, slots=True)
class _CandidateFunction:
    path: str
    module: tuple[str, ...]
    node: ast.FunctionDef | ast.AsyncFunctionDef
    local_functions: Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef]
    imported_functions: Mapping[str, tuple[tuple[str, ...], str]]
    imported_modules: Mapping[str, tuple[str, ...]]
    shadowed_names: frozenset[str]
    scope_nodes: tuple[ast.AST, ...]
    opaque_scope: bool


@dataclass(frozen=True, slots=True)
class _LiteralDbCall:
    path: str
    call: ast.Call
    statement: str
    parameters: ast.expr | None
    positive_bindings: frozenset[str]


@dataclass(frozen=True, slots=True)
class _CandidateCall:
    target: _CandidateFunction
    call: ast.Call


@dataclass(frozen=True, slots=True)
class _TrialCallFrame:
    function: _CandidateFunction
    positive_bindings: frozenset[str] = frozenset()


def _trial_literal_archive_identity_issue(
    parsed: Mapping[str, ast.Module],
) -> SemanticValidationIssue | None:
    """Reject only closed literal fake archive IDs reachable from trial."""

    functions = _candidate_functions(parsed)
    entry = functions.get((("lifecycle",), "trial"))
    if entry is None:
        return None
    pending = [_TrialCallFrame(entry)]
    visited: set[tuple[tuple[str, ...], str, frozenset[str]]] = set()
    calls: list[_LiteralDbCall] = []
    while pending:
        frame = pending.pop()
        function = frame.function
        key = (function.module, function.node.name, frame.positive_bindings)
        if key in visited:
            continue
        visited.add(key)
        if len(visited) > _TRIAL_CALL_FRAME_LIMIT:
            return None
        if function.opaque_scope:
            # Dynamic namespace access means the statically visible call graph
            # is not closed enough to attribute a literal write to trial.
            return None
        calls.extend(_literal_db_calls(frame))
        for candidate_call in _direct_candidate_calls(function, functions):
            positive_bindings = _bound_positive_call_arguments(
                candidate_call.target.node,
                candidate_call.call,
                frame.positive_bindings,
            )
            pending.append(
                _TrialCallFrame(
                    function=candidate_call.target,
                    positive_bindings=positive_bindings,
                )
            )

    for call in sorted(calls, key=lambda item: (item.path, _node_position(item.call))):
        if _literal_archive_identity_argument(
            call.statement,
            call.parameters,
            call.positive_bindings,
        ):
            return SemanticValidationIssue(
                rule=_TRIAL_LITERAL_ARCHIVE_ID_RULE,
                path=call.path,
                line=call.call.lineno,
            )
    return None


def _candidate_functions(
    parsed: Mapping[str, ast.Module],
) -> Mapping[tuple[tuple[str, ...], str], _CandidateFunction]:
    result: dict[tuple[tuple[str, ...], str], _CandidateFunction] = {}
    reachable_modules = _trial_import_closure(parsed)
    for path in sorted(parsed):
        module = _module_name(path)
        if module not in reachable_modules:
            continue
        tree = parsed[path]
        function_nodes: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function_nodes.setdefault(node.name, []).append(node)
        top_level_functions = {
            name: nodes[0] for name, nodes in function_nodes.items() if len(nodes) == 1
        }
        module_rebindings = _module_rebound_function_names(tree, function_nodes)
        imported_functions, imported_modules = _relative_import_bindings(
            tree,
            module=module,
            parsed=parsed,
        )
        for name, node in top_level_functions.items():
            if name in module_rebindings:
                continue
            scope_nodes = _function_scope_nodes(node)
            result[(module, name)] = _CandidateFunction(
                path=path,
                module=module,
                node=node,
                local_functions=top_level_functions,
                imported_functions=imported_functions,
                imported_modules=imported_modules,
                shadowed_names=_function_shadowed_names(node, scope_nodes),
                scope_nodes=scope_nodes,
                opaque_scope=_function_has_opaque_scope(scope_nodes),
            )
    return result


def _module_rebound_function_names(
    tree: ast.Module,
    functions: Mapping[str, list[ast.FunctionDef | ast.AsyncFunctionDef]],
) -> frozenset[str]:
    result: set[str] = set()
    for name, nodes in functions.items():
        if len(nodes) != 1:
            result.add(name)
            continue
        owner = nodes[0]
        if any(
            statement is not owner and _statement_binds_name(statement, name)
            for statement in tree.body
        ):
            result.add(name)
    return frozenset(result)


def _statement_binds_name(statement: ast.stmt, name: str) -> bool:
    if isinstance(statement, ast.Assign):
        return any(_target_binds_name(target, name) for target in statement.targets)
    if isinstance(statement, ast.AnnAssign):
        return _target_binds_name(statement.target, name)
    if isinstance(statement, ast.AugAssign):
        return _target_binds_name(statement.target, name)
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return statement.name == name
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return any(
            (alias.asname or alias.name.split(".", 1)[0]) == name
            for alias in statement.names
        )
    return False


def _target_binds_name(target: ast.expr, name: str) -> bool:
    return any(
        isinstance(node, ast.Name)
        and isinstance(node.ctx, (ast.Store, ast.Del))
        and node.id == name
        for node in ast.walk(target)
    )


def _trial_import_closure(
    parsed: Mapping[str, ast.Module],
) -> frozenset[tuple[str, ...]]:
    by_module = {_module_name(path): tree for path, tree in parsed.items()}
    pending = [("lifecycle",)]
    visited: set[tuple[str, ...]] = set()
    while pending:
        module = pending.pop()
        if module in visited:
            continue
        visited.add(module)
        tree = by_module.get(module)
        if tree is None:
            continue
        package = module if _module_path_is_package(module, parsed) else module[:-1]
        for statement in tree.body:
            if not isinstance(statement, ast.ImportFrom) or statement.level < 1:
                continue
            base = _resolved_relative_module(
                package,
                statement.level,
                statement.module,
            )
            if base is None:
                continue
            if base in by_module:
                pending.append(base)
            for alias in statement.names:
                candidate = (*base, alias.name)
                if alias.name != "*" and candidate in by_module:
                    pending.append(candidate)
    return frozenset(visited)


def _module_name(path: str) -> tuple[str, ...]:
    parts = tuple(path.split("/"))
    if parts[-1] == "__init__.py":
        return parts[:-1]
    return (*parts[:-1], parts[-1][:-3])


def _relative_import_bindings(
    tree: ast.Module,
    *,
    module: tuple[str, ...],
    parsed: Mapping[str, ast.Module],
) -> tuple[
    Mapping[str, tuple[tuple[str, ...], str]],
    Mapping[str, tuple[str, ...]],
]:
    available_modules = {_module_name(path) for path in parsed}
    package = module if _module_path_is_package(module, parsed) else module[:-1]
    functions: dict[str, tuple[tuple[str, ...], str]] = {}
    modules: dict[str, tuple[str, ...]] = {}
    ambiguous: set[str] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.ImportFrom) or statement.level < 1:
            continue
        base = _resolved_relative_module(
            package,
            statement.level,
            statement.module,
        )
        if base is None:
            continue
        for alias in statement.names:
            if alias.name == "*":
                continue
            binding = alias.asname or alias.name
            if binding in ambiguous:
                continue
            imported_module = (*base, alias.name)
            if imported_module in available_modules:
                value: object = imported_module
                existing: object = modules.get(binding) or functions.get(binding)
                if existing is not None and existing != value:
                    modules.pop(binding, None)
                    functions.pop(binding, None)
                    ambiguous.add(binding)
                else:
                    modules[binding] = imported_module
            elif base in available_modules:
                value = (base, alias.name)
                existing = modules.get(binding) or functions.get(binding)
                if existing is not None and existing != value:
                    modules.pop(binding, None)
                    functions.pop(binding, None)
                    ambiguous.add(binding)
                else:
                    functions[binding] = value
    return functions, modules


def _module_path_is_package(
    module: tuple[str, ...],
    parsed: Mapping[str, ast.Module],
) -> bool:
    return "/".join((*module, "__init__.py")) in parsed


def _resolved_relative_module(
    package: tuple[str, ...],
    level: int,
    imported: str | None,
) -> tuple[str, ...] | None:
    if level > len(package) + 1:
        return None
    base = package[: len(package) - (level - 1)]
    if imported:
        base = (*base, *imported.split("."))
    return base


def _function_has_opaque_scope(
    nodes: tuple[ast.AST, ...],
) -> bool:
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in _DYNAMIC_SCOPE_NAMES:
                return True
        elif isinstance(node, ast.Attribute) and node.attr in _DYNAMIC_SCOPE_ATTRIBUTES:
            return True
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.Lambda)):
            return True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return True
    return False


def _function_shadowed_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
) -> frozenset[str]:
    result = set(_argument_names(function.args))
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            result.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            result.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            result.update(
                alias.asname or alias.name.split(".", 1)[0] for alias in node.names
            )
        elif isinstance(node, ast.ExceptHandler) and node.name:
            result.add(node.name)
    return frozenset(result)


def _literal_db_calls(frame: _TrialCallFrame) -> tuple[_LiteralDbCall, ...]:
    function = frame.function
    result: list[_LiteralDbCall] = []
    for node in function.scope_nodes:
        if not isinstance(node, ast.Call) or not _is_direct_ctx_db_method(node.func):
            continue
        literal = _literal_db_call_arguments(node)
        if literal is not None:
            statement, parameters = literal
            result.append(
                _LiteralDbCall(
                    path=function.path,
                    call=node,
                    statement=statement,
                    parameters=parameters,
                    positive_bindings=frame.positive_bindings,
                )
            )
    return tuple(result)


def _is_direct_ctx_db_method(function: ast.expr) -> bool:
    parts = _attribute_parts(function)
    return bool(
        parts is not None
        and len(parts) == 3
        and parts[:2] == ("ctx", "db")
        and parts[2] in {"execute", "scalar", "scalars"}
    )


def _literal_db_call_arguments(
    call: ast.Call,
) -> tuple[str, ast.expr | None] | None:
    if len(call.args) > 2 or any(item.arg is None for item in call.keywords):
        return None
    statement_node: ast.expr | None = call.args[0] if call.args else None
    parameters: ast.expr | None = call.args[1] if len(call.args) == 2 else None
    for keyword in call.keywords:
        if keyword.arg in {"sql", "statement"}:
            if statement_node is not None:
                return None
            statement_node = keyword.value
        elif keyword.arg == "parameters":
            if parameters is not None:
                return None
            parameters = keyword.value
        else:
            return None
    if not isinstance(statement_node, ast.Constant) or not isinstance(
        statement_node.value,
        str,
    ):
        return None
    return statement_node.value, parameters


def _direct_candidate_calls(
    function: _CandidateFunction,
    functions: Mapping[tuple[tuple[str, ...], str], _CandidateFunction],
) -> tuple[_CandidateCall, ...]:
    result: list[_CandidateCall] = []
    for node in function.scope_nodes:
        if not isinstance(node, ast.Call):
            continue
        target: tuple[tuple[str, ...], str] | None = None
        if isinstance(node.func, ast.Name):
            if (
                node.func.id not in function.shadowed_names
                and node.func.id in function.local_functions
            ):
                target = (function.module, node.func.id)
            elif node.func.id not in function.shadowed_names:
                target = function.imported_functions.get(node.func.id)
        elif (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.attr != "__call__"
        ):
            imported_module = (
                None
                if node.func.value.id in function.shadowed_names
                else function.imported_modules.get(node.func.value.id)
            )
            if imported_module is not None:
                target = (imported_module, node.func.attr)
        resolved = functions.get(target) if target is not None else None
        if resolved is not None:
            result.append(_CandidateCall(target=resolved, call=node))
    return tuple(result)


def _bound_positive_call_arguments(
    target: ast.FunctionDef | ast.AsyncFunctionDef,
    call: ast.Call,
    caller_positive_bindings: frozenset[str],
) -> frozenset[str]:
    arguments = target.args
    if (
        arguments.posonlyargs
        or arguments.vararg is not None
        or arguments.kwarg is not None
        or any(keyword.arg is None for keyword in call.keywords)
    ):
        return frozenset()
    positional_parameters = tuple(arguments.args)
    if len(call.args) > len(positional_parameters):
        return frozenset()
    bound: dict[str, ast.expr] = {
        parameter.arg: value
        for parameter, value in zip(positional_parameters, call.args)
    }
    parameters = {
        parameter.arg for parameter in (*positional_parameters, *arguments.kwonlyargs)
    }
    for keyword in call.keywords:
        assert keyword.arg is not None
        if keyword.arg not in parameters or keyword.arg in bound:
            return frozenset()
        bound[keyword.arg] = keyword.value
    return frozenset(
        name
        for name, value in bound.items()
        if _positive_integer_expression(value, caller_positive_bindings)
    )


def _literal_archive_identity_argument(
    statement: str,
    parameters: ast.expr | None,
    positive_bindings: frozenset[str],
) -> bool:
    rewritten = _rewrite_sql_parameters(statement)
    if rewritten is None:
        return False
    try:
        parsed = parse_sql(rewritten)
    except ParseError:
        return False
    if len(parsed) != 1 or not isinstance(parsed[0].stmt, pg_ast.InsertStmt):
        return False
    insert = parsed[0].stmt
    select = insert.selectStmt
    if (
        insert.withClause is not None
        or not insert.cols
        or not isinstance(select, pg_ast.SelectStmt)
        or not select.valuesLists
    ):
        return False
    columns = tuple(str(column.name) for column in insert.cols)
    if not any(column in _ARCHIVE_ID_COLUMNS for column in columns):
        return False
    values = tuple(tuple(row) for row in select.valuesLists)
    if any(len(row) != len(columns) for row in values):
        return False
    arguments = _static_sql_parameter_arguments(parameters)
    for row in values:
        for column, value in zip(columns, row, strict=True):
            if column not in _ARCHIVE_ID_COLUMNS:
                continue
            if _positive_sql_integer_literal(value):
                return True
            if arguments is None:
                continue
            expression = _sql_value_expression(value, arguments)
            if _positive_integer_expression(expression, positive_bindings):
                return True
    return False


def _positive_sql_integer_literal(value: pg_ast.Node) -> bool:
    return bool(
        isinstance(value, pg_ast.A_Const)
        and isinstance(value.val, pg_ast.Integer)
        and int(value.val.ival) > 0
    )


@dataclass(frozen=True, slots=True)
class _SqlArguments:
    positional: tuple[ast.expr, ...] | None = None
    named: Mapping[str, ast.expr] | None = None


def _static_sql_parameter_arguments(
    parameters: ast.expr | None,
) -> _SqlArguments | None:
    if parameters is None or (
        isinstance(parameters, ast.Constant) and parameters.value is None
    ):
        return _SqlArguments()
    if isinstance(parameters, (ast.List, ast.Tuple)):
        if any(isinstance(item, ast.Starred) for item in parameters.elts):
            return None
        return _SqlArguments(positional=tuple(parameters.elts))
    if isinstance(parameters, ast.Dict):
        values: dict[str, ast.expr] = {}
        for key, value in zip(parameters.keys, parameters.values, strict=True):
            if (
                not isinstance(key, ast.Constant)
                or not isinstance(key.value, str)
                or key.value in values
            ):
                return None
            values[key.value] = value
        return _SqlArguments(named=values)
    return None


def _rewrite_sql_parameters(statement: str) -> str | None:
    result: list[str] = []
    index = 0
    positional_index = 0
    state = "plain"
    dollar_tag = ""
    while index < len(statement):
        char = statement[index]
        pair = statement[index : index + 2]
        if state == "plain":
            if pair == "--":
                state = "line_comment"
                result.append(pair)
                index += 2
                continue
            if pair == "/*":
                state = "block_comment"
                result.append(pair)
                index += 2
                continue
            if char == "'":
                state = "single"
            elif char == '"':
                state = "double"
            elif char == "$":
                end = statement.find("$", index + 1)
                if end >= 0:
                    candidate = statement[index : end + 1]
                    tag = candidate[1:-1]
                    if (not tag or (tag[0].isalpha() or tag[0] == "_")) and all(
                        item.isalnum() or item == "_" for item in tag
                    ):
                        dollar_tag = candidate
                        closing = statement.find(dollar_tag, end + 1)
                        if closing < 0:
                            return None
                        result.append(statement[index : closing + len(dollar_tag)])
                        index = closing + len(dollar_tag)
                        continue
            elif pair == "%s":
                result.append(f"{_SQL_PARAMETER_SENTINEL_PREFIX}p_{positional_index}()")
                positional_index += 1
                index += 2
                continue
            elif pair == "%%":
                result.append(pair)
                index += 2
                continue
            elif (
                char == "%"
                and index + 2 < len(statement)
                and statement[index + 1] == "("
            ):
                end = statement.find(")s", index + 2)
                if end < 0:
                    return None
                name = statement[index + 2 : end]
                if not name or not all(item.isalnum() or item == "_" for item in name):
                    return None
                encoded = name.encode().hex()
                result.append(f"{_SQL_PARAMETER_SENTINEL_PREFIX}n_{encoded}()")
                index = end + 2
                continue
            result.append(char)
            index += 1
            continue
        result.append(char)
        index += 1
        if state == "line_comment" and char == "\n":
            state = "plain"
        elif state == "block_comment" and pair == "*/":
            result.append("/")
            index += 1
            state = "plain"
        elif state in {"single", "double"}:
            quote = "'" if state == "single" else '"'
            if char == quote:
                if index < len(statement) and statement[index] == quote:
                    result.append(quote)
                    index += 1
                else:
                    state = "plain"
    if state not in {"plain", "line_comment"}:
        return None
    return "".join(result)


def _sql_value_expression(
    value: pg_ast.Node,
    arguments: _SqlArguments,
) -> ast.expr | None:
    if not isinstance(value, pg_ast.FuncCall) or len(value.funcname) != 1:
        return None
    name = getattr(value.funcname[0], "sval", None)
    if not isinstance(name, str):
        return None
    positional = _POSITIONAL_SQL_PARAMETER.fullmatch(name)
    if positional is not None:
        if arguments.positional is None:
            return None
        index = int(positional.group(1))
        return (
            arguments.positional[index] if index < len(arguments.positional) else None
        )
    named = _NAMED_SQL_PARAMETER.fullmatch(name)
    if named is None or arguments.named is None:
        return None
    try:
        key = bytes.fromhex(named.group(1)).decode()
    except (UnicodeDecodeError, ValueError):
        return None
    return arguments.named.get(key)


def _positive_integer_expression(
    node: ast.expr | None,
    positive_bindings: frozenset[str],
) -> bool:
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        return node.id in positive_bindings
    if isinstance(node, ast.Constant):
        return type(node.value) is int and node.value > 0
    return bool(
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.UAdd)
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
        and node.operand.value > 0
    )


def _integer_literal_expression(node: ast.expr | None) -> bool:
    if isinstance(node, ast.Constant):
        return type(node.value) is int
    return bool(
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.USub, ast.UAdd))
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    )


def _runtime_api_issue(
    tree: ast.Module,
    path: str,
) -> SemanticValidationIssue | None:
    """Reject only closed, directly typed or single-alias API mistakes."""

    issues: list[SemanticValidationIssue] = []
    functions = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ),
        key=_node_position,
    )
    for function in functions:
        if not _function_may_use_runtime_api(function):
            continue
        issues.extend(
            _runtime_api_function_issues(
                function,
                path,
                builtin_getattr=_resolves_builtin_getattr(tree, function),
            )
        )
    return min(issues, key=lambda item: (item.line, item.rule), default=None)


def _function_may_use_runtime_api(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    relevant = (
        _UNSUPPORTED_CTX_DB_METHODS
        | _HELPER_RESPONSE_INVALID_FIELDS
        | frozenset({"apex_domain_id"})
    )
    return any(
        (isinstance(node, ast.Attribute) and node.attr in relevant)
        or (
            isinstance(node, ast.Call)
            and len(node.args) >= 2
            and _literal_string(node.args[1]) in _HELPER_RESPONSE_INVALID_FIELDS
        )
        for node in ast.walk(function)
    )


def _runtime_api_function_issues(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    path: str,
    *,
    builtin_getattr: bool,
) -> tuple[SemanticValidationIssue, ...]:
    nodes = _function_scope_nodes(function)
    helper_bindings = _closed_helper_response_bindings(function, nodes)
    allowed_getattrs = _closed_runtime_getattrs(
        function,
        nodes,
        helper_bindings,
        builtin_getattr=builtin_getattr,
    )
    if not _closed_runtime_ctx(function, nodes, allowed_getattrs):
        return ()
    database_bindings = _closed_database_client_bindings(
        function,
        nodes,
        allowed_getattrs,
    )
    issues: list[SemanticValidationIssue] = []
    for node in nodes:
        if isinstance(node, ast.Attribute):
            parts = _attribute_parts(node)
            direct_unsupported_db = bool(
                parts is not None
                and len(parts) == 3
                and parts[:2] == ("ctx", "db")
                and parts[2] in _UNSUPPORTED_CTX_DB_METHODS
            )
            bound_unsupported_db = bool(
                node.attr in _UNSUPPORTED_CTX_DB_METHODS
                and _is_bound_database_client(node.value, node, database_bindings)
            )
            if direct_unsupported_db or bound_unsupported_db:
                issues.append(
                    SemanticValidationIssue(
                        rule=_UNSUPPORTED_CTX_DB_METHOD_RULE,
                        path=path,
                        line=node.lineno,
                    )
                )
            elif node.attr in _HELPER_RESPONSE_INVALID_FIELDS and (
                _is_direct_helper_response(node.value)
                or _is_bound_helper_response(node.value, node, helper_bindings)
            ):
                issues.append(
                    SemanticValidationIssue(
                        rule=_UNSUPPORTED_HELPER_RESPONSE_MEMBER_RULE,
                        path=path,
                        line=node.lineno,
                    )
                )
        elif (
            isinstance(node, ast.Subscript)
            and _literal_string(node.slice) in _HELPER_RESPONSE_INVALID_FIELDS
            and (
                _is_direct_helper_response(node.value)
                or _is_bound_helper_response(node.value, node, helper_bindings)
            )
        ):
            issues.append(
                SemanticValidationIssue(
                    rule=_UNSUPPORTED_HELPER_RESPONSE_MEMBER_RULE,
                    path=path,
                    line=node.lineno,
                )
            )
        elif (
            isinstance(node, ast.Call)
            and id(node.func) in allowed_getattrs
            and len(node.args) >= 2
            and _literal_string(node.args[1]) in _HELPER_RESPONSE_INVALID_FIELDS
        ):
            issues.append(
                SemanticValidationIssue(
                    rule=_UNSUPPORTED_HELPER_RESPONSE_MEMBER_RULE,
                    path=path,
                    line=node.lineno,
                )
            )
        elif isinstance(node, ast.Compare) and _literal_apex_identity_compare(node):
            issues.append(
                SemanticValidationIssue(
                    rule=_LITERAL_APEX_DOMAIN_ID_RULE,
                    path=path,
                    line=node.lineno,
                )
            )
    return tuple(issues)


def _closed_runtime_ctx(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
    allowed_getattrs: frozenset[int],
) -> bool:
    if "ctx" not in _argument_names(function.args):
        return False
    for node in nodes:
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and node.id == "ctx"
        ):
            return False
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if (
                node.id in _RUNTIME_OPAQUE_SCOPE_NAMES
                and id(node) not in allowed_getattrs
            ):
                return False
        if isinstance(node, (ast.Global, ast.Nonlocal)) and "ctx" in node.names:
            return False
    return True


def _resolves_builtin_getattr(
    tree: ast.Module,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    """Return whether a bare ``getattr`` has a closed built-in binding."""

    if function not in tree.body:
        # Enclosing function and class scopes are intentionally not resolved.
        return False
    nodes = _function_scope_nodes(function)
    if "getattr" in _function_shadowed_names(function, nodes):
        return False
    if any(
        isinstance(node, (ast.Global, ast.Nonlocal)) and "getattr" in node.names
        for node in ast.walk(tree)
    ):
        return False
    for node in _module_scope_nodes(tree):
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in _RUNTIME_OPAQUE_SCOPE_NAMES
        ):
            return False
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and node.id == "getattr"
        ):
            return False
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == "getattr"
        ):
            return False
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
            alias.name == "*"
            or (alias.asname or alias.name.split(".", 1)[0]) == "getattr"
            for alias in node.names
        ):
            return False
        if isinstance(node, ast.ExceptHandler) and node.name == "getattr":
            return False
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == "getattr":
            return False
        if isinstance(node, ast.MatchMapping) and node.rest == "getattr":
            return False
    return True


def _module_scope_nodes(tree: ast.Module) -> tuple[ast.AST, ...]:
    result: list[ast.AST] = []
    pending = list(reversed(tree.body))
    boundaries = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    while pending:
        current = pending.pop()
        result.append(current)
        if isinstance(current, boundaries):
            continue
        pending.extend(reversed(tuple(ast.iter_child_nodes(current))))
    return tuple(result)


def _closed_runtime_getattrs(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
    helper_bindings: Mapping[str, tuple[int, int]],
    *,
    builtin_getattr: bool,
) -> frozenset[int]:
    if not builtin_getattr:
        return frozenset()
    safe: set[int] = set()
    seen: set[int] = set()
    for node in nodes:
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and isinstance(node.func.ctx, ast.Load)
            and node.func.id == "getattr"
        ):
            continue
        seen.add(id(node.func))
        if node.keywords or len(node.args) not in {2, 3}:
            continue
        target, member = node.args[:2]
        if (
            len(node.args) == 2
            and isinstance(target, ast.Name)
            and target.id == "ctx"
            and _literal_string(member) == "db"
        ):
            safe.add(id(node.func))
            continue
        if _literal_string(member) in _HELPER_RESPONSE_INVALID_FIELDS and (
            _is_direct_helper_response(target)
            or _is_bound_helper_response(target, node, helper_bindings)
        ):
            safe.add(id(node.func))
    return frozenset(safe if safe == seen else ())


def _closed_database_client_bindings(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
    allowed_getattrs: frozenset[int],
) -> Mapping[str, tuple[int, int]]:
    candidates: dict[str, ast.Name] = {}
    writes: dict[str, list[ast.Name]] = {}
    implicit = _runtime_implicit_bindings(function, nodes)
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            writes.setdefault(node.id, []).append(node)
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and _is_database_client_source(node.value, allowed_getattrs)
        ):
            candidates[node.targets[0].id] = node.targets[0]
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
            and _is_database_client_source(node.value, allowed_getattrs)
        ):
            candidates[node.target.id] = node.target
    return {
        name: _node_position(target)
        for name, target in candidates.items()
        if name not in implicit
        and len(writes.get(name, ())) == 1
        and writes[name][0] is target
    }


def _is_database_client_source(
    node: ast.AST,
    allowed_getattrs: frozenset[int],
) -> bool:
    if _attribute_parts(node) == ("ctx", "db"):
        return True
    return bool(
        isinstance(node, ast.Call)
        and id(node.func) in allowed_getattrs
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Name)
        and isinstance(node.args[0].ctx, ast.Load)
        and node.args[0].id == "ctx"
        and _literal_string(node.args[1]) == "db"
    )


def _runtime_implicit_bindings(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
) -> set[str]:
    implicit = set(_argument_names(function.args))
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            implicit.update(
                alias.asname or alias.name.split(".", 1)[0] for alias in node.names
            )
        elif isinstance(node, ast.ExceptHandler) and node.name:
            implicit.add(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            implicit.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            implicit.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            implicit.add(node.rest)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            implicit.update(node.names)
    return implicit


def _is_bound_database_client(
    node: ast.AST,
    member: ast.AST,
    bindings: Mapping[str, tuple[int, int]],
) -> bool:
    return bool(
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in bindings
        and bindings[node.id] < _node_position(member)
    )


def _closed_helper_response_bindings(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
) -> Mapping[str, tuple[int, int]]:
    candidates: dict[str, ast.Name] = {}
    writes: dict[str, list[ast.Name]] = {}
    implicit = _runtime_implicit_bindings(function, nodes)
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            writes.setdefault(node.id, []).append(node)
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and _is_direct_helper_response(node.value)
        ):
            candidates[node.targets[0].id] = node.targets[0]
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
            and _is_direct_helper_response(node.value)
        ):
            candidates[node.target.id] = node.target
    return {
        name: _node_position(target)
        for name, target in candidates.items()
        if name not in implicit
        and len(writes.get(name, ())) == 1
        and writes[name][0] is target
    }


def _is_direct_helper_response(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    parts = _attribute_parts(node.func)
    return parts in {
        ("ctx", "http", "get"),
        ("ctx", "http", "post"),
        ("ctx", "browser", "fetch"),
    }


def _is_bound_helper_response(
    node: ast.AST,
    member: ast.AST,
    bindings: Mapping[str, tuple[int, int]],
) -> bool:
    return bool(
        isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in bindings
        and bindings[node.id] < _node_position(member)
    )


def _literal_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _literal_apex_identity_compare(node: ast.Compare) -> bool:
    operands = (node.left, *node.comparators)
    return any(
        isinstance(operator, (ast.Eq, ast.NotEq))
        and (
            (
                _is_apex_domain_id(left)
                and _integer_literal_expression(right)
            )
            or (
                _is_apex_domain_id(right)
                and _integer_literal_expression(left)
            )
        )
        for operator, left, right in zip(
            node.ops,
            operands[:-1],
            operands[1:],
            strict=True,
        )
    )


def _is_apex_domain_id(node: ast.AST) -> bool:
    return _attribute_parts(node) == ("ctx", "apex_domain_id")


def _pagination_batch_issue(
    tree: ast.Module,
    path: str,
) -> SemanticValidationIssue | None:
    for owner in ast.walk(tree):
        expression: ast.expr | None = None
        if isinstance(owner, (ast.If, ast.While)):
            expression = owner.test
        elif isinstance(owner, ast.Return):
            expression = owner.value
        if expression is not None:
            compare = _first_offending_pagination_compare(expression)
            if compare is not None:
                return _pagination_issue(path, compare)

    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        compare = _one_hop_pagination_compare(function)
        if compare is not None:
            return _pagination_issue(path, compare)
    return None


def _pagination_issue(path: str, compare: ast.Compare) -> SemanticValidationIssue:
    return SemanticValidationIssue(
        rule=_PAGINATION_BATCH_RULE,
        path=path,
        line=compare.lineno,
    )


def _first_offending_pagination_compare(node: ast.AST) -> ast.Compare | None:
    pending = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.Lambda):
            continue
        if isinstance(current, ast.Compare) and _is_bad_pagination_compare(current):
            return current
        pending.extend(reversed(tuple(ast.iter_child_nodes(current))))
    return None


def _is_bad_pagination_compare(node: ast.Compare) -> bool:
    operands = (node.left, *node.comparators)
    return any(
        isinstance(operator, _ORDERING_COMPARISONS)
        and (
            _is_ordinal_times_batch_length(left)
            or _is_ordinal_times_batch_length(right)
        )
        for operator, left, right in zip(
            node.ops,
            operands[:-1],
            operands[1:],
            strict=True,
        )
    )


@dataclass(frozen=True, slots=True)
class _NameBinding:
    name: str
    position: tuple[int, int]
    compare: ast.Compare | None = None


def _one_hop_pagination_compare(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> ast.Compare | None:
    nodes = tuple(_function_scope_nodes(function))
    bindings = _function_name_bindings(function, nodes)
    consumers: list[ast.expr] = []
    for node in nodes:
        if isinstance(node, (ast.If, ast.While)):
            consumers.append(node.test)
        elif isinstance(node, ast.Return) and node.value is not None:
            consumers.append(node.value)

    by_name: dict[str, list[_NameBinding]] = {}
    for binding in bindings:
        by_name.setdefault(binding.name, []).append(binding)
    for values in by_name.values():
        values.sort(key=lambda item: item.position)

    for expression in consumers:
        for node in _evaluated_expression_nodes(expression):
            if not isinstance(node, ast.Name) or not isinstance(
                node.ctx,
                ast.Load,
            ):
                continue
            candidates = [
                item
                for item in by_name.get(node.id, ())
                if item.position < _node_position(node)
            ]
            if candidates and candidates[-1].compare is not None:
                return candidates[-1].compare
    return None


def _function_name_bindings(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    nodes: tuple[ast.AST, ...],
) -> tuple[_NameBinding, ...]:
    bad_targets: dict[int, ast.Compare] = {}
    for node in nodes:
        value: ast.expr | None = None
        targets: tuple[ast.expr, ...] = ()
        if isinstance(node, ast.Assign):
            value = node.value
            targets = tuple(node.targets)
        elif isinstance(node, ast.AnnAssign):
            value = node.value
            targets = (node.target,)
        if not isinstance(value, ast.Compare) or not _is_bad_pagination_compare(value):
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                bad_targets[id(target)] = value

    bindings: list[_NameBinding] = []
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bindings.append(
                _NameBinding(
                    name=node.id,
                    position=_node_position(node),
                    compare=bad_targets.get(id(node)),
                )
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node is not function:
                bindings.append(
                    _NameBinding(name=node.name, position=_node_position(node))
                )
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bindings.extend(
                _NameBinding(
                    name=alias.asname or alias.name.split(".", 1)[0],
                    position=_node_position(node),
                )
                for alias in node.names
            )
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bindings.append(_NameBinding(name=node.name, position=_node_position(node)))
    return tuple(bindings)


def _function_scope_nodes(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[ast.AST, ...]:
    result: list[ast.AST] = []
    pending = list(reversed(function.body))
    scope_boundaries = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    while pending:
        current = pending.pop()
        result.append(current)
        if isinstance(current, scope_boundaries):
            continue
        pending.extend(reversed(tuple(ast.iter_child_nodes(current))))
    return tuple(result)


def _evaluated_expression_nodes(node: ast.AST) -> tuple[ast.AST, ...]:
    result: list[ast.AST] = []
    pending = [node]
    while pending:
        current = pending.pop()
        result.append(current)
        if isinstance(current, ast.Lambda):
            continue
        pending.extend(reversed(tuple(ast.iter_child_nodes(current))))
    return tuple(result)


def _node_position(node: ast.AST) -> tuple[int, int]:
    return (int(getattr(node, "lineno", 0)), int(getattr(node, "col_offset", 0)))


def _is_ordinal_times_batch_length(node: ast.AST) -> bool:
    if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Mult):
        return False
    pairs = ((node.left, node.right), (node.right, node.left))
    return any(
        _is_dynamic_ordinal(ordinal) and _is_dynamic_length(batch_length)
        for ordinal, batch_length in pairs
    )


def _is_dynamic_ordinal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return False
    return not _is_dynamic_length(node)


def _is_dynamic_length(node: ast.AST) -> bool:
    return bool(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "len"
        and len(node.args) == 1
        and not node.keywords
        and not isinstance(
            node.args[0],
            (ast.Constant, ast.Dict, ast.List, ast.Set, ast.Tuple),
        )
    )


def _literal_scheduler_plan_id_issue(
    tree: ast.Module,
    path: str,
) -> SemanticValidationIssue | None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        literal = _literal_scheduler_plan_id(node)
        if literal is not None:
            return SemanticValidationIssue(
                rule=_LITERAL_PLAN_ID_RULE,
                path=path,
                line=literal.lineno,
            )
    return None


def _literal_scheduler_plan_id(node: ast.Dict) -> ast.expr | None:
    entries: dict[str, ast.expr] = {}
    for key, value in zip(node.keys, node.values, strict=True):
        if (
            not isinstance(key, ast.Constant)
            or not isinstance(key.value, str)
            or key.value in entries
        ):
            return None
        entries[key.value] = value
    if entries.keys() != _SCHEDULER_REQUEST_KEYS:
        return None
    kind = entries["kind"]
    if not isinstance(kind, ast.Constant) or kind.value != "plan":
        return None
    plan_id = entries["plan_id"]
    if _integer_literal_expression(plan_id):
        return plan_id
    return None


def _unreachable_all_failed_issue(
    tree: ast.Module,
    path: str,
) -> SemanticValidationIssue | None:
    functions = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ),
        key=_node_position,
    )
    for function in functions:
        comparison = _unreachable_all_failed_comparison(function)
        if comparison is not None:
            return SemanticValidationIssue(
                rule=_UNREACHABLE_ALL_FAILED_RULE,
                path=path,
                line=comparison.lineno,
            )
    return None


@dataclass(frozen=True, slots=True)
class _AllFailedFunctionFacts:
    nodes: tuple[ast.AST, ...]
    names: Mapping[str, tuple[ast.Name, ...]]
    writes: Mapping[str, tuple[ast.Name, ...]]
    implicit_bindings: frozenset[str]
    has_open_scope: bool


@dataclass(frozen=True, slots=True)
class _AllFailedGuard:
    statement_index: int
    statement: ast.If
    failure_name: str
    failure_term: ast.Name
    raise_read: ast.Name
    zero_comparisons: tuple[tuple[str, ast.Compare], ...]


@dataclass(frozen=True, slots=True)
class _AllFailedTransition:
    statement_index: int
    failure_name: str
    failure_receiver: ast.Name
    append_call: ast.Call
    flag_name: str
    counter_name: str
    increment: ast.AugAssign


def _unreachable_all_failed_comparison(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> ast.Compare | None:
    facts = _all_failed_function_facts(function)
    if facts.has_open_scope:
        return None
    body = function.body
    empty_lists, zeroes = _top_level_initializers(body)
    transitions: dict[tuple[str, str], _AllFailedTransition | None] = {}
    guards: list[_AllFailedGuard] = []
    for statement_index, statement in enumerate(body):
        if isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
            transition = _loop_failure_transition(statement, statement_index)
            if transition is not None:
                key = (transition.failure_name, transition.counter_name)
                transitions[key] = transition if key not in transitions else None
        elif isinstance(statement, ast.If):
            guard = _closed_all_failed_guard(statement, statement_index)
            if guard is not None:
                guards.append(guard)

    for guard in guards:
        for counter_name, comparison in guard.zero_comparisons:
            transition = transitions.get((guard.failure_name, counter_name))
            if (
                transition is None
                or transition.statement_index + 1 != guard.statement_index
            ):
                continue
            failure_init = _unique_initializer(
                empty_lists,
                guard.failure_name,
                transition.statement_index,
            )
            counter_init = _unique_initializer(
                zeroes,
                counter_name,
                transition.statement_index,
            )
            if failure_init is None or counter_init is None:
                continue
            if guard.failure_name in facts.implicit_bindings:
                continue
            if counter_name in facts.implicit_bindings:
                continue
            if transition.flag_name in facts.implicit_bindings:
                continue
            if not _closed_failure_accumulator(
                facts,
                guard,
                transition,
                failure_init,
            ):
                continue
            if not _closed_counter_writes(
                facts,
                counter_name,
                counter_init,
                transition.increment,
            ):
                continue
            return comparison
    return None


def _all_failed_function_facts(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> _AllFailedFunctionFacts:
    nodes = _function_scope_nodes(function)
    names: dict[str, list[ast.Name]] = {}
    writes: dict[str, list[ast.Name]] = {}
    implicit_bindings: set[str] = set()
    has_open_scope = False
    for node in nodes:
        if isinstance(node, ast.Name):
            names.setdefault(node.id, []).append(node)
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                writes.setdefault(node.id, []).append(node)
            elif isinstance(node.ctx, ast.Load) and node.id in _DYNAMIC_SCOPE_NAMES:
                has_open_scope = True
        elif isinstance(node, ast.Attribute) and node.attr in _DYNAMIC_SCOPE_ATTRIBUTES:
            has_open_scope = True
        elif isinstance(node, (ast.ClassDef, ast.Lambda)):
            has_open_scope = True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            has_open_scope = True
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            has_open_scope = True
        elif isinstance(node, ast.ExceptHandler) and node.name:
            implicit_bindings.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            implicit_bindings.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            implicit_bindings.add(node.rest)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            implicit_bindings.update(
                alias.asname or alias.name.split(".", 1)[0] for alias in node.names
            )
    implicit_bindings.update(_argument_names(function.args))
    return _AllFailedFunctionFacts(
        nodes=nodes,
        names={name: tuple(items) for name, items in names.items()},
        writes={name: tuple(items) for name, items in writes.items()},
        implicit_bindings=frozenset(implicit_bindings),
        has_open_scope=has_open_scope,
    )


def _argument_names(arguments: ast.arguments) -> tuple[str, ...]:
    result = [
        item.arg
        for item in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
    ]
    if arguments.vararg is not None:
        result.append(arguments.vararg.arg)
    if arguments.kwarg is not None:
        result.append(arguments.kwarg.arg)
    return tuple(result)


def _closed_all_failed_guard(
    node: ast.If,
    statement_index: int,
) -> _AllFailedGuard | None:
    if node.orelse or len(node.body) != 1 or not isinstance(node.body[0], ast.Raise):
        return None
    terms = _and_terms(node.test)
    if terms is None or len(terms) not in (2, 3):
        return None
    failure_terms = tuple(
        term
        for term in terms
        if isinstance(term, ast.Name) and isinstance(term.ctx, ast.Load)
    )
    if len(failure_terms) != 1:
        return None
    zero_comparisons = tuple(
        pair for term in terms if (pair := _name_equal_to_zero(term)) is not None
    )
    if len(zero_comparisons) != len(terms) - 1:
        return None
    names = (failure_terms[0].id, *(name for name, _ in zero_comparisons))
    if len(set(names)) != len(names):
        return None
    raise_read = _pure_failure_raise(node.body[0], failure_terms[0].id)
    if raise_read is None:
        return None
    return _AllFailedGuard(
        statement_index=statement_index,
        statement=node,
        failure_name=failure_terms[0].id,
        failure_term=failure_terms[0],
        raise_read=raise_read,
        zero_comparisons=zero_comparisons,
    )


def _and_terms(node: ast.expr) -> tuple[ast.expr, ...] | None:
    if not isinstance(node, ast.BoolOp) or not isinstance(node.op, ast.And):
        return None
    result: list[ast.expr] = []
    pending = list(reversed(node.values))
    while pending:
        current = pending.pop()
        if isinstance(current, ast.BoolOp) and isinstance(current.op, ast.And):
            pending.extend(reversed(current.values))
        else:
            result.append(current)
    return tuple(result)


def _name_equal_to_zero(node: ast.expr) -> tuple[str, ast.Compare] | None:
    if (
        not isinstance(node, ast.Compare)
        or len(node.ops) != 1
        or not isinstance(node.ops[0], ast.Eq)
        or len(node.comparators) != 1
    ):
        return None
    left, right = node.left, node.comparators[0]
    for name, zero in ((left, right), (right, left)):
        if (
            isinstance(name, ast.Name)
            and isinstance(name.ctx, ast.Load)
            and isinstance(zero, ast.Constant)
            and type(zero.value) is int
            and zero.value == 0
        ):
            return name.id, node
    return None


def _pure_failure_raise(node: ast.Raise, name: str) -> ast.Name | None:
    if node.exc is None or node.cause is not None:
        return None
    return _pure_failure_read(node.exc, name)


def _pure_failure_read(node: ast.expr, name: str) -> ast.Name | None:
    if isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id == name:
            return node
        return None
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        if not _pure_literal_subscript(node.slice):
            return None
        return _pure_failure_read(node.value, name)
    return None


def _pure_literal_subscript(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, str)) and not isinstance(node.value, bool)
    return bool(
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    )


def _loop_failure_transition(
    loop: ast.For | ast.AsyncFor | ast.While,
    statement_index: int,
) -> _AllFailedTransition | None:
    if loop.orelse:
        return None
    tries = [
        (index, statement)
        for index, statement in enumerate(loop.body)
        if isinstance(statement, ast.Try)
    ]
    if len(tries) != 1:
        return None
    try_index, statement = tries[0]
    if statement.orelse or statement.finalbody or len(statement.handlers) != 1:
        return None
    handler_transition = _handler_failure_transition(statement.handlers[0])
    if handler_transition is None:
        return None
    failure_name, receiver, append_call, flag_name = handler_transition
    classifiers: list[tuple[int, str, ast.AugAssign]] = []
    for index, candidate in enumerate(loop.body[try_index + 1 :], try_index + 1):
        classified = _false_branch_increment(candidate)
        if classified is not None and classified[0] == flag_name:
            classifiers.append((index, classified[1], classified[2]))
    if len(classifiers) != 1:
        return None
    classifier_index, counter_name, increment = classifiers[0]
    if any(
        _statement_interrupts_flag(statement, flag_name)
        for statement in loop.body[try_index + 1 : classifier_index]
    ):
        return None
    return _AllFailedTransition(
        statement_index=statement_index,
        failure_name=failure_name,
        failure_receiver=receiver,
        append_call=append_call,
        flag_name=flag_name,
        counter_name=counter_name,
        increment=increment,
    )


def _statement_interrupts_flag(statement: ast.stmt, flag_name: str) -> bool:
    for node in ast.walk(statement):
        if isinstance(node, (ast.Break, ast.Continue, ast.Return, ast.Raise)):
            return True
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and node.id == flag_name
        ):
            return True
    return False


def _false_branch_increment(
    statement: ast.stmt,
) -> tuple[str, str, ast.AugAssign] | None:
    if (
        not isinstance(statement, ast.If)
        or not isinstance(statement.test, ast.Name)
        or not isinstance(statement.test.ctx, ast.Load)
        or len(statement.orelse) != 1
    ):
        return None
    increment = statement.orelse[0]
    if (
        not isinstance(increment, ast.AugAssign)
        or not isinstance(increment.target, ast.Name)
        or not isinstance(increment.op, ast.Add)
        or not isinstance(increment.value, ast.Constant)
        or type(increment.value.value) is not int
        or increment.value.value <= 0
    ):
        return None
    return statement.test.id, increment.target.id, increment


def _handler_failure_transition(
    handler: ast.ExceptHandler,
) -> tuple[str, ast.Name, ast.Call, str] | None:
    append_entries: list[tuple[str, ast.Name, ast.Call]] = []
    false_entries: list[tuple[str, ast.Name]] = []
    for statement in handler.body:
        append = _direct_append_call(statement)
        if append is not None:
            append_entries.append(append)
        assignment = _direct_false_assignment(statement)
        if assignment is not None:
            false_entries.append(assignment)
    if len(append_entries) != 1 or len(false_entries) != 1:
        return None
    failure_name, receiver, append_call = append_entries[0]
    flag_name, false_target = false_entries[0]
    stores: list[ast.Name] = []
    for statement in handler.body:
        for node in ast.walk(statement):
            if isinstance(node, (ast.Break, ast.Continue, ast.Return, ast.Raise)):
                return None
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, (ast.Store, ast.Del))
                and node.id == flag_name
            ):
                stores.append(node)
    if {id(node) for node in stores} != {id(false_target)}:
        return None
    return failure_name, receiver, append_call, flag_name


def _direct_append_call(
    statement: ast.stmt,
) -> tuple[str, ast.Name, ast.Call] | None:
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return None
    call = statement.value
    function = call.func
    if (
        isinstance(function, ast.Attribute)
        and function.attr == "append"
        and isinstance(function.value, ast.Name)
        and isinstance(function.value.ctx, ast.Load)
    ):
        return function.value.id, function.value, call
    return None


def _direct_false_assignment(statement: ast.stmt) -> tuple[str, ast.Name] | None:
    if (
        isinstance(statement, ast.Assign)
        and len(statement.targets) == 1
        and isinstance(statement.targets[0], ast.Name)
        and isinstance(statement.value, ast.Constant)
        and statement.value.value is False
    ):
        return statement.targets[0].id, statement.targets[0]
    return None


def _top_level_initializers(
    statements: list[ast.stmt],
) -> tuple[
    Mapping[str, tuple[tuple[int, ast.Name], ...]],
    Mapping[str, tuple[tuple[int, ast.Name], ...]],
]:
    empty_lists: dict[str, list[tuple[int, ast.Name]]] = {}
    zeroes: dict[str, list[tuple[int, ast.Name]]] = {}
    for index, statement in enumerate(statements):
        if (
            not isinstance(statement, ast.Assign)
            or len(statement.targets) != 1
            or not isinstance(statement.targets[0], ast.Name)
        ):
            continue
        target = statement.targets[0]
        if isinstance(statement.value, ast.List) and not statement.value.elts:
            empty_lists.setdefault(target.id, []).append((index, target))
        elif (
            isinstance(statement.value, ast.Constant)
            and type(statement.value.value) is int
            and statement.value.value == 0
        ):
            zeroes.setdefault(target.id, []).append((index, target))
    return (
        {name: tuple(items) for name, items in empty_lists.items()},
        {name: tuple(items) for name, items in zeroes.items()},
    )


def _unique_initializer(
    initializers: Mapping[str, tuple[tuple[int, ast.Name], ...]],
    name: str,
    before_index: int,
) -> ast.Name | None:
    entries = initializers.get(name, ())
    if len(entries) != 1 or entries[0][0] >= before_index:
        return None
    return entries[0][1]


def _closed_failure_accumulator(
    facts: _AllFailedFunctionFacts,
    guard: _AllFailedGuard,
    transition: _AllFailedTransition,
    initializer: ast.Name,
) -> bool:
    uses = facts.names.get(guard.failure_name, ())
    if len(uses) != 4:
        return False
    allowed = {
        id(initializer),
        id(transition.failure_receiver),
        id(guard.failure_term),
        id(guard.raise_read),
    }
    return {id(node) for node in uses} == allowed


def _closed_counter_writes(
    facts: _AllFailedFunctionFacts,
    name: str,
    initializer: ast.Name,
    increment: ast.AugAssign,
) -> bool:
    writes = facts.writes.get(name, ())
    if len(writes) != 2:
        return False
    return {id(node) for node in writes} == {
        id(initializer),
        id(increment.target),
    }


class _BroadCatchCapabilityVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self._path = path
        self._broad_depth = 0
        self._issue: SemanticValidationIssue | None = None

    def find(self, tree: ast.Module) -> SemanticValidationIssue | None:
        self.visit(tree)
        return self._issue

    def visit_Try(self, node: ast.Try) -> None:  # noqa: N802
        catches_broad = any(_is_broad_handler(item) for item in node.handlers)
        if catches_broad:
            self._broad_depth += 1
        for statement in node.body:
            self.visit(statement)
        if catches_broad:
            self._broad_depth -= 1
        for handler in node.handlers:
            self.visit(handler)
        for statement in node.orelse:
            self.visit(statement)
        for statement in node.finalbody:
            self.visit(statement)

    visit_TryStar = visit_Try

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        if (
            self._issue is None
            and self._broad_depth
            and _is_direct_ctx_capability(node.func)
        ):
            self._issue = SemanticValidationIssue(
                rule=_BROAD_CAPABILITY_CATCH_RULE,
                path=self._path,
                line=node.lineno,
            )
            return
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._visit_function(node)

    def visit_AsyncFunctionDef(  # noqa: N802
        self,
        node: ast.AsyncFunctionDef,
    ) -> None:
        self._visit_function(node)

    def _visit_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        previous = self._broad_depth
        self._broad_depth = 0
        for statement in node.body:
            self.visit(statement)
        self._broad_depth = previous

    def visit_Lambda(self, node: ast.Lambda) -> None:  # noqa: N802
        previous = self._broad_depth
        self._broad_depth = 0
        self.visit(node.body)
        self._broad_depth = previous


def _is_broad_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    pending = [handler.type]
    while pending:
        current = pending.pop()
        if isinstance(current, (ast.Tuple, ast.List)):
            pending.extend(current.elts)
            continue
        name = _qualified_name(current)
        if name is not None and name.rsplit(".", 1)[-1] in _BROAD_EXCEPTION_NAMES:
            return True
    return False


def _is_direct_ctx_capability(function: ast.AST) -> bool:
    parts = _attribute_parts(function)
    if parts is None or len(parts) < 2 or parts[0] != "ctx":
        return False
    if parts[1] in _DIRECT_CAPABILITIES:
        return len(parts) == 2
    return parts[1] in _CAPABILITY_NAMESPACES and len(parts) >= 3


def _attribute_parts(node: ast.AST) -> tuple[str, ...] | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    parts.reverse()
    return tuple(parts)


def _qualified_name(node: ast.AST) -> str | None:
    parts = _attribute_parts(node)
    return None if parts is None else ".".join(parts)

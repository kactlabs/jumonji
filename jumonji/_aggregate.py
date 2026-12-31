"""Aggregation pipeline execution (spec item J18).

This module implements MongoDB's aggregation pipeline with stages like $match, $group,
$project, $sort, $limit, $skip, $unwind, $lookup, $graphLookup, $setWindowFields, etc.
"""

from __future__ import annotations

import copy
import datetime
from collections import defaultdict
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

from jumonji._codes import FAILED_TO_PARSE, command_failure
from jumonji._compare import compare
from jumonji._expr import (
    MISSING,
    compile_expression,
    expr_compare,
    get_path,
    is_nullish,
    to_bool,
)
from jumonji._match import compile_filter
from jumonji.cursor import evaluate_let
from jumonji._query import compile_projection, resolve, sort_documents
from jumonji._values import Document, copy_value, encode_value
from jumonji.errors import OperationFailure, UnsupportedFeature

# Type aliases
Stage = Callable[[list[Document]], list[Document]]
Accumulator = Callable[[list[Any]], Any]


def _fail(code: int, message: str) -> Exception:
    """Create an OperationFailure for aggregation errors."""
    return command_failure(code, message)


# ============================================================================
# STAGE: $match - Filter documents (like find filter)
# ============================================================================


def _stage_match(spec: Any) -> Stage:
    """$match: Filter documents using query operators."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$match requires an object")
    
    matcher = compile_filter(spec)
    
    def execute(docs: list[Document]) -> list[Document]:
        return [doc for doc in docs if matcher(doc)]
    
    return execute


# ============================================================================
# STAGE: $project - Reshape documents (include/exclude/compute fields)
# ============================================================================


def _stage_project(spec: Any) -> Stage:
    """$project: Reshape documents by including, excluding, or computing fields."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$project requires an object")
    
    # Compile field expressions
    expressions: dict[str, Any] = {}
    exclude_id = False
    include_mode = None  # True = inclusion, False = exclusion, None = computed only
    
    for key, value in spec.items():
        if key == "_id":
            if value == 0 or value is False:
                exclude_id = True
            continue
        
        if value == 1 or value is True:
            if include_mode is False:
                raise _fail(FAILED_TO_PARSE, "Cannot mix inclusion and exclusion in $project")
            include_mode = True
            expressions[key] = None  # Mark as inclusion
        elif value == 0 or value is False:
            if include_mode is True:
                raise _fail(FAILED_TO_PARSE, "Cannot mix inclusion and exclusion in $project")
            include_mode = False
            expressions[key] = None  # Mark as exclusion
        else:
            # Computed field (expression)
            expressions[key] = compile_expression(encode_value(value))
    
    def execute(docs: list[Document]) -> list[Document]:
        result = []
        for doc in docs:
            if include_mode is False:
                # Exclusion mode: start with doc, remove fields
                new_doc = copy.copy(doc)
                for key in expressions.keys():
                    new_doc.pop(key, None)
                if exclude_id:
                    new_doc.pop("_id", None)
            else:
                # Inclusion or computed mode: build new doc
                new_doc: Document = {}
                if not exclude_id and "_id" in doc:
                    new_doc["_id"] = doc["_id"]
                
                for key, expr in expressions.items():
                    if expr is None:
                        # Inclusion
                        if key in doc:
                            new_doc[key] = doc[key]
                    else:
                        # Computed field
                        value = expr(doc, {})
                        if value is not MISSING:
                            new_doc[key] = value
            
            result.append(new_doc)
        return result
    
    return execute


# ============================================================================
# STAGE: $group - Group documents and compute aggregates
# ============================================================================


def _stage_group(spec: Any) -> Stage:
    """$group: Group documents by a key and compute aggregates."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$group requires an object")
    
    if "_id" not in spec:
        raise _fail(40414, "a group specification must include an _id")
    
    # Compile the grouping key expression
    group_key_expr = compile_expression(encode_value(spec["_id"]))
    
    # Compile accumulator expressions
    accumulators: dict[str, tuple[str, Any]] = {}
    for field, value in spec.items():
        if field == "_id":
            continue
        
        if not isinstance(value, Mapping) or len(value) != 1:
            raise _fail(
                FAILED_TO_PARSE,
                f"The field '{field}' must be an accumulator object"
            )
        
        op_name = list(value.keys())[0]
        op_arg = list(value.values())[0]
        
        if not op_name.startswith("$"):
            raise _fail(FAILED_TO_PARSE, f"Unknown accumulator: {op_name}")
        
        accumulators[field] = (op_name, compile_expression(encode_value(op_arg)))
    
    def execute(docs: list[Document]) -> list[Document]:
        # Group documents by key
        groups: dict[Any, list[Document]] = defaultdict(list)
        
        for doc in docs:
            key = group_key_expr(doc, {})
            if key is MISSING:
                key = None
            hashable_key = _make_hashable(key)
            groups[hashable_key].append(doc)
        
        # Compute aggregates for each group
        result = []
        for group_key, group_docs in groups.items():
            new_doc: Document = {"_id": _restore_from_hashable(group_key)}
            
            for field, (op_name, op_expr) in accumulators.items():
                new_doc[field] = _compute_accumulator(op_name, op_expr, group_docs)
            
            result.append(new_doc)
        
        return result
    
    return execute


def _make_hashable(value: Any) -> Any:
    """Convert value to hashable type for use as dict key."""
    if isinstance(value, list):
        return tuple(_make_hashable(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _make_hashable(v)) for k, v in value.items()))
    return value


def _restore_from_hashable(value: Any) -> Any:
    """Restore original value from hashable representation."""
    if isinstance(value, tuple):
        # Could be list or dict
        if value and isinstance(value[0], tuple) and len(value[0]) == 2:
            # Likely a dict
            try:
                return dict(value)
            except (TypeError, ValueError):
                return list(value)
        return list(value)
    return value


def _compute_accumulator(op_name: str, op_expr: Any, docs: list[Document]) -> Any:
    """Compute accumulator value for a group."""
    if op_name == "$sum":
        total = 0
        for doc in docs:
            value = op_expr(doc, {})
            if value == 1:  # Count
                total += 1
            elif isinstance(value, (int, float)):
                total += value
        return total
    
    elif op_name == "$avg":
        values = [op_expr(doc, {}) for doc in docs]
        numbers = [v for v in values if isinstance(v, (int, float)) and not is_nullish(v)]
        return sum(numbers) / len(numbers) if numbers else None
    
    elif op_name == "$min":
        values = [op_expr(doc, {}) for doc in docs]
        non_null = [v for v in values if not is_nullish(v)]
        if not non_null:
            return None
        return min(non_null, key=lambda v: (expr_compare(v, None), v))
    
    elif op_name == "$max":
        values = [op_expr(doc, {}) for doc in docs]
        non_null = [v for v in values if not is_nullish(v)]
        if not non_null:
            return None
        return max(non_null, key=lambda v: (expr_compare(v, None), v))
    
    elif op_name == "$push":
        return [op_expr(doc, {}) for doc in docs]
    
    elif op_name == "$addToSet":
        values = [op_expr(doc, {}) for doc in docs]
        # Remove duplicates while preserving order
        seen = set()
        result = []
        for v in values:
            hashable_v = _make_hashable(v)
            if hashable_v not in seen:
                seen.add(hashable_v)
                result.append(v)
        return result
    
    elif op_name == "$first":
        return op_expr(docs[0], {}) if docs else None
    
    elif op_name == "$last":
        return op_expr(docs[-1], {}) if docs else None
    
    else:
        raise UnsupportedFeature(f"accumulator {op_name}", "J18")


# ============================================================================
# STAGE: $sort - Sort documents
# ============================================================================


def _stage_sort(spec: Any) -> Stage:
    """$sort: Sort documents by one or more fields."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$sort requires an object")
    
    sort_keys = [(k, v) for k, v in spec.items()]
    
    def execute(docs: list[Document]) -> list[Document]:
        return sort_documents(docs, sort_keys)
    
    return execute


# ============================================================================
# STAGE: $limit - Limit number of documents
# ============================================================================


def _stage_limit(spec: Any) -> Stage:
    """$limit: Limit the number of documents."""
    if not isinstance(spec, int) or spec <= 0:
        raise _fail(FAILED_TO_PARSE, "$limit requires a positive integer")
    
    def execute(docs: list[Document]) -> list[Document]:
        return docs[:spec]
    
    return execute


# ============================================================================
# STAGE: $skip - Skip documents
# ============================================================================


def _stage_skip(spec: Any) -> Stage:
    """$skip: Skip a number of documents."""
    if not isinstance(spec, int) or spec < 0:
        raise _fail(FAILED_TO_PARSE, "$skip requires a non-negative integer")
    
    def execute(docs: list[Document]) -> list[Document]:
        return docs[spec:]
    
    return execute


# ============================================================================
# STAGE: $unwind - Deconstruct an array field
# ============================================================================


def _stage_unwind(spec: Any) -> Stage:
    """$unwind: Deconstruct an array field into multiple documents."""
    # Simple form: "$fieldName"
    if isinstance(spec, str):
        if not spec.startswith("$"):
            raise _fail(FAILED_TO_PARSE, "$unwind field path must start with $")
        path = spec[1:].split(".")
        preserve_null = False
        include_index = None
    # Extended form: {path: "$field", preserveNullAndEmptyArrays: true}
    elif isinstance(spec, Mapping):
        if "path" not in spec:
            raise _fail(FAILED_TO_PARSE, "$unwind requires a 'path' field")
        field_path = spec["path"]
        if not isinstance(field_path, str) or not field_path.startswith("$"):
            raise _fail(FAILED_TO_PARSE, "$unwind path must be a string starting with $")
        path = field_path[1:].split(".")
        preserve_null = spec.get("preserveNullAndEmptyArrays", False)
        include_index = spec.get("includeArrayIndex")
    else:
        raise _fail(FAILED_TO_PARSE, "$unwind must be a string or object")
    
    def execute(docs: list[Document]) -> list[Document]:
        result = []
        for doc in docs:
            value = get_path(doc, path)
            
            if isinstance(value, list):
                if len(value) == 0:
                    if preserve_null:
                        result.append(copy.copy(doc))
                else:
                    for idx, item in enumerate(value):
                        new_doc = copy.copy(doc)
                        _set_path(new_doc, path, item)
                        if include_index:
                            new_doc[include_index] = idx
                        result.append(new_doc)
            else:
                # Not an array
                if preserve_null or value is MISSING:
                    result.append(copy.copy(doc))
        
        return result
    
    return execute


def _set_path(doc: Document, path: list[str], value: Any) -> None:
    """Set a nested field in a document."""
    for i, part in enumerate(path[:-1]):
        if part not in doc or not isinstance(doc[part], dict):
            doc[part] = {}
        doc = doc[part]
    doc[path[-1]] = value


# ============================================================================
# STAGE: $lookup - Join with another collection
# ============================================================================


def _stage_lookup(spec: Any, get_collection: Callable[[str], Any]) -> Stage:
    """$lookup: Perform a left outer join with another collection."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$lookup requires an object")
    
    required_fields = {"from", "localField", "foreignField", "as"}
    if not required_fields.issubset(spec.keys()):
        missing = required_fields - set(spec.keys())
        raise _fail(FAILED_TO_PARSE, f"$lookup missing required fields: {missing}")
    
    from_collection = spec["from"]
    local_field = spec["localField"]
    foreign_field = spec["foreignField"]
    as_field = spec["as"]
    
    def execute(docs: list[Document]) -> list[Document]:
        # Get foreign collection
        foreign_coll = get_collection(from_collection)
        if foreign_coll is None:
            # Collection doesn't exist, return empty arrays
            for doc in docs:
                doc[as_field] = []
            return docs
        
        # Get all foreign documents
        foreign_docs = list(foreign_coll.values())
        
        result = []
        for doc in docs:
            # Get local value
            local_val = resolve(doc, local_field.split("."))
            local_val = local_val[0] if local_val else None
            
            # Find matching foreign documents
            matches = []
            for foreign_doc in foreign_docs:
                foreign_val = resolve(foreign_doc, foreign_field.split("."))
                foreign_val = foreign_val[0] if foreign_val else None
                
                if compare(local_val, foreign_val) == 0:
                    matches.append(copy_value(foreign_doc))
            
            new_doc = copy.copy(doc)
            new_doc[as_field] = matches
            result.append(new_doc)
        
        return result
    
    return execute


# ============================================================================
# STAGE: $graphLookup - Recursive graph traversal
# ============================================================================


def _stage_graph_lookup(spec: Any, get_collection: Callable[[str], Any]) -> Stage:
    """$graphLookup: Perform recursive graph traversal."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$graphLookup requires an object")
    
    required = {"from", "startWith", "connectFromField", "connectToField", "as"}
    if not required.issubset(spec.keys()):
        raise _fail(FAILED_TO_PARSE, f"$graphLookup missing required fields")
    
    from_collection = spec["from"]
    start_with_expr = compile_expression(encode_value(spec["startWith"]))
    connect_from = spec["connectFromField"]
    connect_to = spec["connectToField"]
    as_field = spec["as"]
    max_depth = spec.get("maxDepth", None)
    depth_field = spec.get("depthField", None)
    restrict_search = spec.get("restrictSearchWithMatch", None)
    
    def execute(docs: list[Document]) -> list[Document]:
        # Get foreign collection
        foreign_coll = get_collection(from_collection)
        if foreign_coll is None:
            for doc in docs:
                doc[as_field] = []
            return docs
        
        # Compile search filter if provided
        search_filter = compile_filter(restrict_search) if restrict_search else None
        
        # Get all foreign documents
        all_foreign = list(foreign_coll.values())
        if search_filter:
            all_foreign = [d for d in all_foreign if search_filter(d)]
        
        # Build index for fast lookup
        foreign_index: dict[Any, list[Document]] = defaultdict(list)
        for fdoc in all_foreign:
            to_val = resolve(fdoc, connect_to.split("."))
            to_val = to_val[0] if to_val else None
            foreign_index[_make_hashable(to_val)].append(fdoc)
        
        result = []
        for doc in docs:
            # Get starting values
            start_values = start_with_expr(doc, {})
            if not isinstance(start_values, list):
                start_values = [start_values]
            
            # Perform BFS traversal
            visited = set()
            matches = []
            queue = [(v, 0) for v in start_values]  # (value, depth)
            
            while queue:
                current_val, depth = queue.pop(0)
                
                if max_depth is not None and depth > max_depth:
                    continue
                
                hashable_val = _make_hashable(current_val)
                if hashable_val in visited:
                    continue
                visited.add(hashable_val)
                
                # Find documents matching current value
                for matched_doc in foreign_index.get(hashable_val, []):
                    result_doc = copy_value(matched_doc)
                    if depth_field:
                        result_doc[depth_field] = depth
                    matches.append(result_doc)
                    
                    # Get next values to traverse
                    from_val = resolve(matched_doc, connect_from.split("."))
                    from_val = from_val[0] if from_val else None
                    if from_val is not None:
                        queue.append((from_val, depth + 1))
            
            new_doc = copy.copy(doc)
            new_doc[as_field] = matches
            result.append(new_doc)
        
        return result
    
    return execute


# ============================================================================
# STAGE: $setWindowFields - Window functions
# ============================================================================


def _stage_set_window_fields(spec: Any) -> Stage:
    """$setWindowFields: Compute window functions over documents."""
    if not isinstance(spec, Mapping):
        raise _fail(FAILED_TO_PARSE, "$setWindowFields requires an object")
    
    partition_by = spec.get("partitionBy")
    sort_by = spec.get("sortBy")
    output = spec.get("output", {})
    
    if not isinstance(output, Mapping):
        raise _fail(FAILED_TO_PARSE, "output must be an object")
    
    # Compile partition key expression
    partition_expr = compile_expression(encode_value(partition_by)) if partition_by else None
    
    # Compile output field expressions
    window_fields: dict[str, tuple[str, Any, Any]] = {}
    for field, value in output.items():
        if not isinstance(value, Mapping):
            raise _fail(FAILED_TO_PARSE, f"output field {field} must be an object")
        
        # Extract window function and window spec
        window_func = None
        window_spec = value.get("window", {"documents": ["unbounded", "current"]})
        
        for key, val in value.items():
            if key == "window":
                continue
            window_func = (key, compile_expression(encode_value(val)))
            break
        
        if window_func is None:
            raise _fail(FAILED_TO_PARSE, f"output field {field} missing window function")
        
        window_fields[field] = (window_func[0], window_func[1], window_spec)
    
    def execute(docs: list[Document]) -> list[Document]:
        if not docs:
            return docs
        
        # Partition documents
        if partition_expr:
            partitions: dict[Any, list[Document]] = defaultdict(list)
            for doc in docs:
                key = partition_expr(doc, {})
                partitions[_make_hashable(key)].append(doc)
        else:
            partitions = {None: docs}
        
        # Sort each partition
        result_docs = []
        for partition_docs in partitions.values():
            if sort_by:
                sort_keys = [(k, v) for k, v in sort_by.items()]
                partition_docs = sort_documents(partition_docs, sort_keys)
            
            # Compute window functions for each document
            for i, doc in enumerate(partition_docs):
                new_doc = copy.copy(doc)
                
                for field, (func_name, func_expr, window_spec) in window_fields.items():
                    # Determine window bounds
                    start, end = _parse_window_bounds(window_spec, i, len(partition_docs))
                    window_docs = partition_docs[start:end+1]
                    
                    # Compute window function
                    new_doc[field] = _compute_window_function(
                        func_name, func_expr, window_docs, doc
                    )
                
                result_docs.append(new_doc)
        
        return result_docs
    
    return execute


def _parse_window_bounds(window_spec: Any, current_idx: int, total: int) -> tuple[int, int]:
    """Parse window specification and return (start_idx, end_idx)."""
    if isinstance(window_spec, Mapping):
        docs_spec = window_spec.get("documents", ["unbounded", "current"])
        
        if isinstance(docs_spec, list) and len(docs_spec) == 2:
            start_spec, end_spec = docs_spec
            
            # Parse start bound
            if start_spec == "unbounded":
                start = 0
            elif start_spec == "current":
                start = current_idx
            elif isinstance(start_spec, int):
                start = max(0, current_idx + start_spec)
            else:
                start = 0
            
            # Parse end bound
            if end_spec == "unbounded":
                end = total - 1
            elif end_spec == "current":
                end = current_idx
            elif isinstance(end_spec, int):
                end = min(total - 1, current_idx + end_spec)
            else:
                end = total - 1
            
            return start, end
    
    return 0, total - 1


def _compute_window_function(
    func_name: str, func_expr: Any, window_docs: list[Document], current_doc: Document
) -> Any:
    """Compute a window function over a window of documents."""
    if func_name == "$sum":
        total = 0
        for doc in window_docs:
            value = func_expr(doc, {})
            if isinstance(value, (int, float)):
                total += value
        return total
    
    elif func_name == "$avg":
        values = [func_expr(doc, {}) for doc in window_docs]
        numbers = [v for v in values if isinstance(v, (int, float))]
        return sum(numbers) / len(numbers) if numbers else None
    
    elif func_name == "$min":
        values = [func_expr(doc, {}) for doc in window_docs]
        non_null = [v for v in values if not is_nullish(v)]
        return min(non_null) if non_null else None
    
    elif func_name == "$max":
        values = [func_expr(doc, {}) for doc in window_docs]
        non_null = [v for v in values if not is_nullish(v)]
        return max(non_null) if non_null else None
    
    elif func_name == "$rank":
        # Rank based on sort order (requires tracking)
        return window_docs.index(current_doc) + 1
    
    elif func_name == "$denseRank":
        return window_docs.index(current_doc) + 1
    
    elif func_name == "$documentNumber":
        return window_docs.index(current_doc) + 1
    
    elif func_name == "$first":
        return func_expr(window_docs[0], {}) if window_docs else None
    
    elif func_name == "$last":
        return func_expr(window_docs[-1], {}) if window_docs else None
    
    elif func_name == "$shift":
        # Get document at offset
        offset = 0  # This should be parsed from the spec
        idx = window_docs.index(current_doc) + offset
        if 0 <= idx < len(window_docs):
            return func_expr(window_docs[idx], {})
        return None
    
    else:
        raise UnsupportedFeature(f"window function {func_name}", "J18")


# ============================================================================
# STAGE: $sortByCount - Group by expression, count matches, sort descending
# ============================================================================


def _stage_sort_by_count(spec: Any) -> Stage:
    """$sortByCount: group by an expression, count documents per group, sort by count desc.

    ``spec`` must be either:
    - a ``$``-prefixed field path string (e.g. ``"$category"``), or
    - a single-operator expression object (e.g. ``{"$toLower": "$status"}``).

    Any other value raises FailedToParse, matching the behaviour of other stages.

    Equivalent to::

        [
            {"$group": {"_id": <spec>, "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
        ]
    """
    # Validate: must be a $-prefixed string or a single-operator expression object.
    if isinstance(spec, str):
        if not spec.startswith("$"):
            raise _fail(
                FAILED_TO_PARSE,
                "the argument to $sortByCount must be a field path, not a constant",
            )
    elif isinstance(spec, Mapping):
        dollar_keys = [k for k in spec if k.startswith("$")]
        if not dollar_keys or len(spec) != 1:
            raise _fail(
                FAILED_TO_PARSE,
                "the argument to $sortByCount must be a field path or single operator expression",
            )
    else:
        raise _fail(
            FAILED_TO_PARSE,
            "the argument to $sortByCount must be a field path or single operator expression",
        )

    group_stage = _stage_group({"_id": spec, "count": {"$sum": 1}})
    sort_stage = _stage_sort({"count": -1})

    def execute(docs: list[Document]) -> list[Document]:
        return sort_stage(group_stage(docs))

    return execute


# ============================================================================
# PIPELINE COMPILER
# ============================================================================

_STAGE_BUILDERS: dict[str, Callable] = {
    "$match": _stage_match,
    "$project": _stage_project,
    "$group": _stage_group,
    "$sort": _stage_sort,
    "$limit": _stage_limit,
    "$skip": _stage_skip,
    "$unwind": _stage_unwind,
    "$setWindowFields": _stage_set_window_fields,
    "$sortByCount": _stage_sort_by_count,
}


def compile_pipeline(
    pipeline: list[Mapping[str, Any]],
    get_collection: Callable[[str], Any] | None = None
) -> Stage:
    """Compile an aggregation pipeline into an executable function.
    
    Args:
        pipeline: List of stage specifications
        get_collection: Function to get collection data by name (for $lookup, $graphLookup)
    
    Returns:
        A function that takes a list of documents and returns the pipeline result
    """
    if not isinstance(pipeline, list):
        raise _fail(FAILED_TO_PARSE, "pipeline must be an array")
    
    stages: list[Stage] = []
    
    for stage_spec in pipeline:
        if not isinstance(stage_spec, Mapping):
            raise _fail(FAILED_TO_PARSE, "each pipeline stage must be an object")
        
        if len(stage_spec) != 1:
            raise _fail(
                FAILED_TO_PARSE,
                "a pipeline stage specification object must contain exactly one field"
            )
        
        stage_name = list(stage_spec.keys())[0]
        stage_arg = list(stage_spec.values())[0]
        
        if not stage_name.startswith("$"):
            raise _fail(FAILED_TO_PARSE, f"unrecognized pipeline stage name: {stage_name}")
        
        # Handle stages that need collection access
        if stage_name == "$lookup":
            if get_collection is None:
                raise _fail(FAILED_TO_PARSE, "$lookup requires collection access")
            stage_fn = _stage_lookup(stage_arg, get_collection)
        elif stage_name == "$graphLookup":
            if get_collection is None:
                raise _fail(FAILED_TO_PARSE, "$graphLookup requires collection access")
            stage_fn = _stage_graph_lookup(stage_arg, get_collection)
        elif stage_name in _STAGE_BUILDERS:
            stage_fn = _STAGE_BUILDERS[stage_name](stage_arg)
        else:
            raise UnsupportedFeature(f"aggregation stage {stage_name}", "J18")
        
        stages.append(stage_fn)
    
    def execute_pipeline(docs: list[Document]) -> list[Document]:
        """Execute all stages in sequence."""
        result = docs
        for stage in stages:
            result = stage(result)
        return result
    
    return execute_pipeline

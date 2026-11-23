---
name: api_contracts
description: Systems engineering skill for verifying public interface contracts, defensive boundary validation, exception hierarchies, and canonical serialization standards. Trigger only when designing or modifying API boundaries, schema validation, data serialization, or external integrations (BASE, TED, IMPIC).
---

# API Contracts & Defensive Boundaries (S2)

This project-scoped skill provides disciplined systems engineering guidance for public API interfaces, schema validators, serialization pipelines, and error handling architectures in **TenderOps**.

Apply these principles selectively to:
- Serialization & deserialization pipelines (JSON, Pydantic models).
- External procurement intelligence API boundaries (Portal BASE, IMPIC, TED).
- Schema validation, input sanitation, and boundary type screening.
- Exception hierarchy design and error propagation contracts.
- Backwards compatibility and format versioning.
- Internal service input/output boundaries.

---

## 1. Defensive Perimeter Validation

### 1.1 Boundary Screening & Type Masquerading Defenses
- **Strict Boundary Screening:** Public API endpoints and service boundaries must screen all inputs before executing domain logic. Never assume callers provide well-typed or well-formed data.
- **Type Masquerading Defenses (Python):** In Python, `isinstance(True, int)` evaluates to `True`. When validating numeric parameters (tender amounts, limits, timestamps, versions), explicitly screen against booleans first:
  ```python
  if isinstance(val, bool) or not isinstance(val, (int, float)):
      raise SchemaValidationError("val must be a number, not bool")
  ```
- **Non-Finite Floating Point Defenses (RFC 8259 Compliance):**
  - Explicitly reject IEEE 754 non-standard floating point values (`math.isnan(val)` and `math.isinf(val)`). Standard JSON does not permit `NaN`, `+Infinity`, or `-Infinity`.
  - When serializing with `json.dumps()`, **always specify `allow_nan=False`**:
    ```python
    json.dumps(payload, allow_nan=False, separators=(",", ":"))
    ```
- **String Boundary Defenses:** Validate that string identifiers (`opportunity_id`, `client_id`, `tender_ref`) are non-empty and not composed exclusively of whitespace.

### 1.2 Immutability & Defensive Copies
- Input payloads and external records must never be mutated in-place. All redactions, sanitizations, or transformations must operate on fresh copies or frozen Pydantic models.
- For nested data structures, apply recursive traversal with circular reference guards.

---

## 2. Exception Hierarchy & Architecture

### 2.1 Strict Domain Exception Inheritance
- Every domain subsystem must define a single root exception (e.g., `TenderOpsError(Exception)`).
- Specific domain exceptions must inherit directly from the intended base class without exception shadowing:
  ```python
  class TenderOpsError(Exception): """Root exception for domain faults"""
  class SchemaValidationError(TenderOpsError): """Input validation fault"""
  class SerializationError(TenderOpsError): """Serialization or framing fault"""
  class ExternalProviderError(TenderOpsError): """Upstream API failure (BASE/TED)"""
  ```
- **Avoid Exception Shadowing:** Never inherit one specific error from another (e.g., `class SerializationError(SchemaValidationError)`) unless explicitly specified in the interface contract. Subclassing creates exception masking where generic handlers intercept unrelated faults.

---

## 3. Targeted Contract Testing Discipline
When implementing or modifying API contracts:
1. **Invalid Value Matrix:** Assert that `NaN`, `Inf`, `bool`, negative amounts, and empty strings raise specific domain exceptions.
2. **Exception Hierarchy Assertions:** Explicitly verify class relationships:
   ```python
   assert issubclass(SerializationError, TenderOpsError)
   assert not issubclass(SerializationError, SchemaValidationError)
   ```
3. **Format Interoperability:** Assert that output JSON parses cleanly in strict RFC 8259 parsers without non-standard tokens.

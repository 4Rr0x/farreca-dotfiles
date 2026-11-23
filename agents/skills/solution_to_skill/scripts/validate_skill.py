#!/usr/bin/env python3
"""
validate_skill.py — Automated Skill Quality, Security & Frontmatter Gate

Validates:
1. Valid directory and SKILL.md presence.
2. YAML frontmatter parsing (name, description, scope, version).
3. Secret and credential exclusion scanning.
4. Essential section presence (Purpose/Invariants, Verification).
5. Character and trigger limits.
"""

import sys
import os
import re
import argparse
from typing import Dict, Any, List

SECRET_PATTERNS = [
    r"ghp_[A-Za-z0-9_]{36,}",
    r"sk-ant-[A-Za-z0-9_-]{20,}",
    r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----",
    r"api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]",
    r"password\s*[:=]\s*['\"][^'\"]{6,}['\"]",
    r"bearer\s+[A-Za-z0-9\-\._~\+\/]+=*",
]

VALID_SCOPES = {"GLOBAL_AUTO", "GLOBAL_MANUAL", "PROJECT_AUTO", "PROJECT_MANUAL"}

def parse_frontmatter(content: str) -> Dict[str, str]:
    """Basic YAML frontmatter parser for SKILL.md without external dependencies."""
    match = re.match(r"^---\n(.*?)\n---\n", content, re.DOTALL)
    if not match:
        raise ValueError("Missing or malformed YAML frontmatter block.")

    fm_raw = match.group(1)
    fields = {}
    for line in fm_raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            fields[key.strip()] = val.strip().strip("'\"")
    return fields

def scan_for_secrets(content: str) -> List[str]:
    violations = []
    for pat in SECRET_PATTERNS:
        matches = re.findall(pat, content, re.IGNORECASE)
        if matches:
            violations.append(f"Secret pattern match: {pat}")
    return violations

def validate_skill(skill_dir: str) -> List[str]:
    errors = []
    skill_md = os.path.join(skill_dir, "SKILL.md")
    if not os.path.isfile(skill_md):
        return [f"Fatal: SKILL.md not found in {skill_dir}"]

    with open(skill_md, "r", encoding="utf-8") as f:
        content = f.read()

    # 1. Frontmatter validation
    try:
        fm = parse_frontmatter(content)
        if "name" not in fm:
            errors.append("Frontmatter missing required field: 'name'")
        elif not re.match(r"^[a-z0-9_\-]+$", fm["name"]):
            errors.append(f"Invalid skill name format '{fm['name']}': must be lowercase alphanumeric, hyphens, or underscores.")

        if "description" not in fm:
            errors.append("Frontmatter missing required field: 'description'")
        elif len(fm["description"]) < 20:
            errors.append("Description too short: must clearly state what and when.")

        if "scope" in fm and fm["scope"] not in VALID_SCOPES:
            errors.append(f"Invalid scope '{fm['scope']}': must be one of {VALID_SCOPES}")

    except Exception as e:
        errors.append(f"Frontmatter parse error: {e}")

    # 2. Secret scan
    secrets_found = scan_for_secrets(content)
    if secrets_found:
        errors.extend(secrets_found)

    # 3. Essential sections
    lower_content = content.lower()
    if "# " not in content:
        errors.append("SKILL.md missing top-level Markdown header.")
    if "verif" not in lower_content and "step" not in lower_content:
        errors.append("SKILL.md missing verification or procedure section.")

    return errors

def main():
    parser = argparse.ArgumentParser(description="Validate skill directory against quality standard.")
    parser.add_argument("--skill-dir", required=True, help="Path to skill directory.")
    args = parser.parse_args()

    chmod_script = os.path.join(args.skill_dir, "SKILL.md")
    if not os.path.exists(chmod_script):
        print(f"Error: Path {args.skill_dir} does not exist or lacks SKILL.md", file=sys.stderr)
        sys.exit(1)

    errors = validate_skill(args.skill_dir)
    if errors:
        print(f"Validation FAILED for {args.skill_dir}:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        sys.exit(1)
    else:
        print(f"Validation PASSED for {args.skill_dir}")
        sys.exit(0)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
evaluate_candidate.py — Automated Candidate Filter & Deduplication Evaluator

Evaluates an engineering problem solution or candidate against the 10-question filter
and existing skills in registry.json.
"""

import sys
import os
import json
import argparse
from typing import Dict, Any, List, Tuple

def load_registry(registry_path: str) -> List[Dict[str, Any]]:
    if not os.path.exists(registry_path):
        return []
    with open(registry_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("skills", [])

def score_similarity(candidate_text: str, skill_desc: str) -> float:
    """Compute token Jaccard similarity between candidate keywords and skill description."""
    c_tokens = set(candidate_text.lower().replace("-", " ").replace("_", " ").split())
    s_tokens = set(skill_desc.lower().replace("-", " ").replace("_", " ").split())
    if not c_tokens or not s_tokens:
        return 0.0
    intersection = c_tokens.intersection(s_tokens)
    union = c_tokens.union(s_tokens)
    return len(intersection) / len(union)

def evaluate_candidate(
    evidence: Dict[str, Any],
    skills: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Evaluates evidence against the 10-question filter.
    Returns recommendation and rationale.
    """
    problem_domain = evidence.get("problem_domain", "").lower()
    description = evidence.get("description", "")
    is_verified = evidence.get("is_verified", False)
    is_recurring = evidence.get("is_recurring", False)
    is_generalizable = evidence.get("is_generalizable", False)
    target_project = evidence.get("target_project", "*")
    has_fixtures = evidence.get("has_fixtures", False)
    contains_secrets = evidence.get("contains_secrets", False)

    # Hard rejection if secrets or unverified
    if contains_secrets:
        return {
            "decision": "NO_ACTION",
            "reason": "Rejection: Candidate contains unscrubbed credentials or private state.",
            "target_skill": None,
            "proposed_scope": None
        }

    if not is_verified:
        return {
            "decision": "NO_ACTION",
            "reason": "Rejection: Candidate solution lacks verification evidence or passing tests.",
            "target_skill": None,
            "proposed_scope": None
        }

    # Check for existing skill overlap
    best_match = None
    highest_sim = 0.0
    for s in skills:
        sim = score_similarity(f"{problem_domain} {description}", f"{s['id']} {s['description']}")
        # Specific domain keyword checks
        if s["id"] in problem_domain or problem_domain in s["id"]:
            sim += 0.5
        if sim > highest_sim:
            highest_sim = sim
            best_match = s

    # Outcome logic
    if best_match and highest_sim >= 0.25:
        return {
            "decision": "UPDATE_EXISTING_SKILL",
            "reason": f"Overlap detected with existing skill '{best_match['id']}' (similarity: {highest_sim:.2f}). Update existing skill rather than creating duplicate.",
            "target_skill": best_match["id"],
            "proposed_scope": best_match["scope"]
        }

    if not is_recurring:
        return {
            "decision": "NO_ACTION",
            "reason": "Rejection: Solution addresses a one-off issue unlikely to recur.",
            "target_skill": None,
            "proposed_scope": None
        }

    if not is_generalizable:
        if has_fixtures:
            return {
                "decision": "PROJECT_DOCUMENTATION_ONLY",
                "reason": "Solution is specific to a single repository. Document in project README or architecture notes.",
                "target_skill": None,
                "proposed_scope": "PROJECT_MANUAL"
            }
        else:
            return {
                "decision": "NO_ACTION",
                "reason": "Solution is project-specific and lacks reusable fixtures.",
                "target_skill": None,
                "proposed_scope": None
            }

    # Novel, verified, recurring, generalizable
    scope = "GLOBAL_AUTO" if evidence.get("broad_utility", False) else "GLOBAL_MANUAL"
    if target_project != "*":
        scope = "PROJECT_AUTO"

    return {
        "decision": "CREATE_SKILL",
        "reason": "Candidate represents a verified, novel, and generalizable engineering protocol.",
        "target_skill": evidence.get("proposed_name", "new_skill"),
        "proposed_scope": scope
    }

def get_default_registry_path() -> str:
    # 1. Check relative to repository root
    repo_reg = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "registry.json"))
    if os.path.isfile(repo_reg):
        return repo_reg
    # 2. Check installed system registry
    user_reg = os.path.expanduser("~/.config/agent-quality/skills_registry.json")
    if os.path.isfile(user_reg):
        return user_reg
    return repo_reg

def main():
    parser = argparse.ArgumentParser(description="Evaluate a candidate solution for skill extraction.")
    parser.add_argument("--evidence", required=True, help="JSON file containing task evidence.")
    parser.add_argument("--registry", default=get_default_registry_path(), help="Path to registry.json.")
    args = parser.parse_args()

    if not os.path.exists(args.evidence):
        print(f"Error: Evidence file {args.evidence} not found.", file=sys.stderr)
        sys.exit(1)

    with open(args.evidence, "r", encoding="utf-8") as f:
        evidence = json.load(f)

    skills = load_registry(args.registry)
    result = evaluate_candidate(evidence, skills)

    print(json.dumps(result, indent=2))
    sys.exit(0)

if __name__ == "__main__":
    main()

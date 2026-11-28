"""Parse a Markdown contract: product context, requirements and the access policy."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

REQUIREMENT = re.compile(r"^- ([A-Z][A-Z0-9]*-\d+)[.:] (.+(?:\n {2,}.+)*)", re.MULTILINE)
ACCESS_BLOCK = re.compile(r"```access[ \t]*\n(.*?)\n```", re.DOTALL)
TARGET = re.compile(r"^Target ID:[ \t]*(\S+)[ \t]*$", re.MULTILINE)
TARGET_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class ContractError(ValueError):
    """The contract cannot be used."""


@dataclass(frozen=True)
class Contract:
    path: Path
    text: str
    sha256: str
    target: str
    context: str
    requirements: dict[str, str]
    access: dict


def load_contract(path: Path) -> Contract:
    path = Path(path).resolve(strict=True)
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    entries = REQUIREMENT.findall(text)
    requirements = {key: " ".join(value.split()) for key, value in entries}
    if not requirements:
        raise ContractError("The contract needs requirement bullets such as '- CART-01. ...'")
    if len(requirements) != len(entries):
        raise ContractError("Requirement IDs must be unique")
    if len(requirements) > 30:
        raise ContractError("A contract may define at most 30 requirements")
    blocks = ACCESS_BLOCK.findall(text)
    if len(blocks) != 1:
        raise ContractError("The contract needs exactly one ```access JSON block")
    try:
        access = json.loads(blocks[0])
    except json.JSONDecodeError as error:
        raise ContractError(f"The access block is not valid JSON: {error}") from error
    if not isinstance(access, dict):
        raise ContractError("The access block must be a JSON object")
    match = TARGET.search(text)
    default = path.parent.name if path.stem == "contract" else path.stem
    target = match[1] if match else re.sub(r"[^a-z0-9]+", "-", default.lower()).strip("-")
    if not TARGET_NAME.fullmatch(target):
        raise ContractError("Target ID must use lowercase letters, digits and hyphens")
    return Contract(
        path=path,
        text=text,
        sha256=hashlib.sha256(raw).hexdigest(),
        target=target,
        context=ACCESS_BLOCK.sub("[access policy omitted]", text).strip(),
        requirements=requirements,
        access=access,
    )

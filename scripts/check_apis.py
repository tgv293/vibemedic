"""Smoke test script for VibeMedic API providers.

Checks:
1. Available Gemini embedding model(s) and embedding dimension (`dim`).
2. Manual tool calling (`AutomaticFunctionCallingConfig(disable=True)`) on
   `gemini-3.5-flash-lite` and `gemini-3.1-flash-lite`.
3. Fallback call to `deepseek-v4.1-flash:free` on Token Harbor via raw httpx
   (skipped automatically if TOKENHARBOR_API_KEY is not set).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
import yaml
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise TypeError("config.yaml must contain a YAML mapping.")
    return data


def check_gemini_embeddings(client: genai.Client) -> None:
    print("\n[1/3] Checking Gemini embedding models...")
    candidates: list[str] = []
    for model in client.models.list():
        name = getattr(model, "name", "") or ""
        actions = getattr(model, "supported_actions", None) or []
        if "embedContent" in actions or "embed" in name.lower():
            clean_name = name.removeprefix("models/")
            candidates.append(clean_name)

    if not candidates:
        print("  WARN: No embedding models found in models.list().")
        return

    print(f"  Found embedding candidates ({len(candidates)}): {', '.join(candidates)}")

    # Prefer gemini-embedding-001 or text-embedding-004 if available
    selected = candidates[0]
    for preferred in ("gemini-embedding-001", "text-embedding-004"):
        if preferred in candidates:
            selected = preferred
            break

    try:
        resp = client.models.embed_content(
            model=selected,
            contents="VibeMedic embedding dimension smoke test.",
        )
        embeddings = getattr(resp, "embeddings", None) or []
        if embeddings and getattr(embeddings[0], "values", None):
            dim = len(embeddings[0].values)
            print(f"  OK: model={selected}, dim={dim}")
        else:
            print(f"  WARN: model={selected} returned no embedding values.")
    except (genai_errors.APIError, httpx.HTTPError, ValueError, RuntimeError) as exc:
        print(f"  ERROR embedding with {selected}: {exc}")


def check_gemini_manual_tool_calling(
    client: genai.Client,
    model_names: list[str],
) -> None:
    print("\n[2/3] Checking manual tool calling (AFC disabled)...")
    probe_tool = types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="list_python_files",
                description="List Python files inside a target repository directory.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "target_dir": types.Schema(
                            type=types.Type.STRING,
                            description="Relative path to the repo directory to scan.",
                        )
                    },
                    required=["target_dir"],
                ),
            )
        ]
    )

    gen_config = types.GenerateContentConfig(
        tools=[probe_tool],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.0,
    )

    for model_name in model_names:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents="Please call list_python_files on the directory 'demo_repo'.",
                config=gen_config,
            )
            calls = getattr(resp, "function_calls", None) or []
            if calls:
                first = calls[0]
                print(
                    f"  OK: model={model_name} proposed tool={first.name} "
                    f"args={dict(first.args or {})} (not auto-executed)"
                )
            else:
                text = (getattr(resp, "text", None) or "").strip()
                print(f"  WARN: model={model_name} did not emit a tool call. text={text[:120]!r}")
        except (genai_errors.APIError, httpx.HTTPError, ValueError, RuntimeError) as exc:
            print(f"  ERROR calling {model_name}: {exc}")


def check_tokenharbor(config: dict[str, Any]) -> None:
    print("\n[3/3] Checking Token Harbor fallback API...")
    th_cfg = config["providers"]["tokenharbor"]
    env_key = th_cfg["env_key"]
    api_key = os.getenv(env_key, "").strip()

    if not api_key:
        print(f"  SKIP: {env_key} is not set in environment / .env.")
        return

    base_url = th_cfg["base_url"].rstrip("/")
    model_name = th_cfg["models"]["fallback_primary"]["name"]
    timeout = float(config.get("runtime", {}).get("request_timeout_seconds", 30))

    url = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model_name,
        "messages": [
            {"role": "user", "content": "Reply with exactly: OK"}
        ],
        "temperature": 0.0,
        "max_tokens": 16,
    }

    try:
        with httpx.Client(timeout=timeout) as http_client:
            resp = http_client.post(url, headers=headers, json=payload)
        if resp.status_code == 200:
            body = resp.json()
            reply = body["choices"][0]["message"]["content"].strip()
            print(f"  OK: model={model_name}, status=200, reply={reply!r}")
        else:
            print(
                f"  ERROR: model={model_name}, status={resp.status_code}, "
                f"body={resp.text[:200]!r}"
            )
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
        print(f"  ERROR calling Token Harbor ({model_name}): {exc}")


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")
    config = load_config()

    gemini_cfg = config["providers"]["gemini"]
    gemini_key = os.getenv(gemini_cfg["env_key"], "").strip()
    if not gemini_key:
        print(f"[Gemini] SKIP: {gemini_cfg['env_key']} is not set in environment / .env.")
    else:
        client = genai.Client(api_key=gemini_key)
        check_gemini_embeddings(client)
        tool_models = list(
            dict.fromkeys(
                [
                    gemini_cfg["models"]["worker"]["name"],
                    gemini_cfg["models"]["evaluator"]["name"],
                ]
            )
        )
        check_gemini_manual_tool_calling(client, tool_models)

    check_tokenharbor(config)


if __name__ == "__main__":
    main()

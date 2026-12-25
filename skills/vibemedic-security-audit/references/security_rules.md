# VibeMedic Security Rules (`VM001`–`VM007`)

Reference notes loaded on demand (Tier 3) when explaining or remediating findings from `scripts/ast_audit.py`.

| Rule ID | Severity | Pattern Detected | Why It Matters | Recommended Remediation |
|---|---|---|---|---|
| `VM001` | `HIGH` | Call to `eval(...)` | Evaluates arbitrary Python expressions; untrusted input leads to code execution. | Use `ast.literal_eval` for literals or explicit parsers (`json.loads`). |
| `VM002` | `HIGH` | Call to `exec(...)` | Executes arbitrary Python statements in the host process. | Replace dynamic execution with declarative dispatch tables or safe functions. |
| `VM003` | `HIGH` | Call to `pickle.loads(...)` / `pickle.load(...)` | Deserializing untrusted pickle streams executes arbitrary constructors. | Use JSON or Pydantic-validated payloads instead of pickle. |
| `VM004` | `HIGH` | `subprocess.*(..., shell=True)` | Passes command strings through a shell, enabling command injection. | Pass an argument list (`["git", "status"]`) and keep `shell=False`. |
| `VM005` | `MEDIUM` | Hardcoded secret assignment (variable name matches `api_key`, `secret`, `token`, `password` with non-empty string literal) | Committing credentials exposes accounts and quotas via repository history. | Read credentials from environment variables (`os.getenv`) or `.env` ignored by Git. |
| `VM006` | `HIGH` | SQL string built via f-string, `.format(...)`, or `%` inside `execute(...)` / `executemany(...)` | Dynamic query string interpolation enables SQL injection. | Use parameterized queries (`cursor.execute("SELECT ... WHERE id = ?", (item_id,))`). |
| `VM007` | `HIGH` | Call to `yaml.load(...)` missing `Loader` or using a non-safe loader (anything other than `SafeLoader`/`CSafeLoader`) | Unsafe YAML loaders can construct arbitrary Python objects from untrusted input. | Use `yaml.safe_load(data)` or `yaml.load(data, Loader=yaml.SafeLoader)`. |

## Scope Note

This reference intentionally avoids linking to nested files so agents never enter reference-loading loops.

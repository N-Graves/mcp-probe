# mcp-probe

[![CI](https://github.com/N-Graves/mcp-probe/actions/workflows/ci.yml/badge.svg)](https://github.com/N-Graves/mcp-probe/actions/workflows/ci.yml)

See what an MCP server really returns before writing code against it.
Python stdlib only. stdio and streamable HTTP.

```
python3 mcp_probe.py tools --http http://127.0.0.1:8182/mcp
python3 mcp_probe.py tools --stdio -- node dist/index.js
python3 mcp_probe.py call status '{}' --http http://127.0.0.1:8182/mcp
python3 mcp_probe.py call some_tool '{"id":1}' --json --stdio -- node dist/index.js
```

- `tools`: every page of `tools/list`, with `RO` for tools annotated `readOnlyHint: true` and the required args.
- `call`: the raw result, then a key-path shape summary (`$.structuredContent.collections[0].name: str`),
  plus the shape of any JSON inside `content[].text`.
- `call` refuses any tool not annotated `readOnlyHint: true`. `--i-know-this-writes` overrides; use it on purpose only.
- Exit codes: 0 ok, 1 server or tool error, 2 bad usage / unknown tool, 3 refused.

HTTP: sends `initialize`, keeps `Mcp-Session-Id`, sends `notifications/initialized`,
reads SSE line by line up to the first complete reply (it does not wait for the stream to close),
and sends `DELETE` to end the session. `--header 'Name: value'` adds headers.

## Quick start

Needs Python 3 and nothing else: standard library only, no install step.

```bash
git clone https://github.com/N-Graves/mcp-probe.git
cd mcp-probe
python3 mcp_probe.py --help
```

Copy `mcp_probe.py` anywhere on your PATH if you want to run it from other folders.

## Tests

```
python3 -m unittest discover -s tests -v
```

12 tests against a fake stdio server and a fake HTTP server that holds its event stream open.
`selftest/probes.json` lets [guard-prover](https://github.com/N-Graves/guard-prover) prove each guard red.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to report a problem or send a change, and [SECURITY.md](SECURITY.md) for reporting a vulnerability privately. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

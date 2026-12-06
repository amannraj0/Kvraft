# kvraft (Python server)

The KVRaft server, Python client library and `kvraft-cli`. See the
[project README](../README.md) for the overview, quick start and design.

```bash
pip install -e ".[dev,client]"
pytest -q                      # full test suite
kvraft-server --config ../deploy/local/node-1.toml
```

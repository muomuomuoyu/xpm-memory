# Published v0.1.0 migration fixture

Contains only the 12 Python modules in `xpm/` plus LICENSE and NOTICE from the published [v0.1.0 tag](https://github.com/muomuomuoyu/xpm-memory/tree/v0.1.0), commit `8402ccc74401adda7f7b146ad8469229a821616c`. Each of the 14 file bytes was checked against its Git blob SHA-1 in the public commit tree. The fixture creates real v1-format stores in an isolated subprocess, never installs v1 as the current package, and needs neither network access nor a local Git branch.

Archive SHA-256: `50ba78698c67f0dc01f575ce7b55e05e939f83b41d01b7c0744c2eb21cf07698`

| Path | Git blob SHA-1 |
|---|---|
| `LICENSE` | `15b232ea02bfa7b51208b362dd3b8cdf161da4ee` |
| `NOTICE` | `6047d239dba80589506c34301228cb845b6625c8` |
| `xpm/__init__.py` | `12749d5efc4a8579fee7e5f7ba9647176b173e17` |
| `xpm/agy_hook.py` | `a3dbfb707ea4eef0cde5c8c4cc865c4931a84cd4` |
| `xpm/cli.py` | `b3d905467ae5eeeb18b0f41c3e7ba4e619c90ddb` |
| `xpm/core.py` | `a7fbb161cb68e720fc0d78e799d8fd9be89c552b` |
| `xpm/governor.py` | `52083f40134e231021a1342eaa722cb59bb4e763` |
| `xpm/hooks.py` | `5142390a9b96f54a4fcd76b11acc685688e2b3d8` |
| `xpm/install.py` | `1d8122c8eca9442a3c71935eac4d611c8828109f` |
| `xpm/native.py` | `80c13da8308d479c084e1318df69d4b88a3dc003` |
| `xpm/registry.py` | `0df8c2dc6d3414580a18b3060909e8c3dc0e9880` |
| `xpm/search.py` | `15d5d522d8b288bc187ed496179bda9d0a04189a` |
| `xpm/storage.py` | `08d4af48cbdfb4faed2e8ea54c8c23a99d1f37aa` |
| `xpm/tasks.py` | `80ba35e75d9fcf55d16b8607531a6d355336a6e1` |

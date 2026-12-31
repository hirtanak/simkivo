# simkivo-gmsh

Gmsh meshing for [`simkivo-model`](../simkivo-model): the shell mesh of the crash box (`mesher: gmsh`, the default) and the mesh of `bench-cylinder`. `simkivo-model` loads this package only for these cases.

It is a package of its own because of its license. **simkivo-gmsh is GPL-3.0-only** ([LICENSE](LICENSE)), while the other Simkivo packages are MIT OR Apache-2.0. Gmsh itself is GPL-2.0-or-later; the binary packages of Gmsh 5.0.0 on PyPI, which `uv.lock` uses, are as a whole under the AGPL-3.0-or-later (Gmsh's `CREDITS.txt`).

`uv sync` in the repository installs it. `uv sync --no-group gmsh` leaves it and Gmsh out; the crash box then needs `mesher: meshnavo`, and `bench-cylinder` is not available.

---

[`simkivo-model`](../simkivo-model) の Gmsh によるメッシュ作成です。クラッシュボックスのシェルメッシュ（既定の `mesher: gmsh`）と `bench-cylinder` のメッシュに使います。`simkivo-model` は、この 2 つのケースでだけ読み込みます。

ライセンスのために別のパッケージにしています。**simkivo-gmsh は GPL-3.0-only** です（[LICENSE](LICENSE)）。ほかの Simkivo のパッケージは MIT OR Apache-2.0 です。Gmsh 自体は GPL-2.0-or-later ですが、`uv.lock` で使う PyPI の Gmsh 5.0.0 のバイナリは、全体として AGPL-3.0-or-later です（Gmsh の `CREDITS.txt`）。

リポジトリでの `uv sync` では導入されます。`uv sync --no-group gmsh` とすると、このパッケージと Gmsh は入りません。その場合、クラッシュボックスは `mesher: meshnavo` が必要で、`bench-cylinder` は使えません。

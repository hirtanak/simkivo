# simkivo-gmsh

Gmsh meshing for [`simkivo-model`](../simkivo-model): the shell mesh of the crash box with `mesher: gmsh` (all runs from before 0.9.0) and the mesh of `bench-cylinder`. `simkivo-model` loads this package only for these cases.

It is a package of its own because of its license. **simkivo-gmsh is GPL-3.0-only** ([LICENSE](LICENSE)), while the other Simkivo packages are MIT OR Apache-2.0. Gmsh itself is GPL-2.0-or-later; the binary packages of Gmsh 5.0.0 on PyPI, which `uv.lock` uses, are as a whole under the AGPL-3.0-or-later (Gmsh's `CREDITS.txt`).

It is **not installed by default and not part of the releases** ([why](../../docs/compliance/licensing-0.9.0.md#gmsh-is-left-out)). For your own use, `uv sync --group gmsh` in the repository adds it and Gmsh.

---

[`simkivo-model`](../simkivo-model) の Gmsh によるメッシュ作成です。`mesher: gmsh` のクラッシュボックス（0.9.0 より前のランはすべてこれ）のシェルメッシュと `bench-cylinder` のメッシュに使います。`simkivo-model` は、この 2 つのケースでだけ読み込みます。

ライセンスのために別のパッケージにしています。**simkivo-gmsh は GPL-3.0-only** です（[LICENSE](LICENSE)）。ほかの Simkivo のパッケージは MIT OR Apache-2.0 です。Gmsh 自体は GPL-2.0-or-later ですが、`uv.lock` で使う PyPI の Gmsh 5.0.0 のバイナリは、全体として AGPL-3.0-or-later です（Gmsh の `CREDITS.txt`）。

**既定では導入せず、リリースにも含めません**（[理由](../../docs/compliance/licensing-0.9.0.md#gmsh-is-left-out)、英語）。自分で使う場合は、リポジトリで `uv sync --group gmsh` を実行すると、Gmsh と一緒に追加されます。

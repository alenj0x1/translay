# Contribuir

[English](CONTRIBUTING.md) | Español

1. Activa las revisiones (una vez por clon):

   ```sh
   git config core.hooksPath .githooks
   git config commit.template .gitmessage
   ```

2. **Todo en el código va en inglés**: nombres, comentarios, textos, registros y mensajes de commit. Un texto que ve la gente pasa por `t()` (`i18n.t()` en Python) con su texto en inglés, y sus traducciones van en `web/i18n/es.json` y `web/i18n/pt.json`. `python tools/i18n.py --check` dice qué falta, y el gancho detiene un commit con texto en español fuera de su lugar. Más en [Idiomas](docs/src/content/docs/es/how-it-works/languages.mdx).

3. Los mensajes siguen [Conventional Commits](https://www.conventionalcommits.org/es/v1.0.0/), en inglés y con un cuerpo que detalle cada cambio:

   ```
   feat(queue): prioritize from the card
   fix(voice): stop trimming reference clips
   docs(api): add an export example
   ```

   Tipos: `feat` `fix` `perf` `refactor` `style` `docs` `test` `build` `ci` `chore` `revert`. Detalle en [Convención de commits](docs/src/content/docs/es/development/commits.mdx).

4. La documentación cambia en el mismo commit que el código: la página de `docs/` que corresponda (en inglés y en `es/`) y una línea en «Unreleased» de [CHANGELOG.md](CHANGELOG.md) y en «Sin publicar» de [CHANGELOG.es.md](CHANGELOG.es.md). Si no escribes en inglés o en español, dilo en el pull request y lo agregamos. El gancho rechaza un `feat`, `fix` o `perf` que toque la app sin eso. Ver [Mantener la documentación](docs/src/content/docs/es/development/docs.mdx).

5. Antes de proponer el cambio:

   ```sh
   python -m pytest tests
   cd docs && npm run build
   ```

Para liberar una versión: [Versiones](docs/src/content/docs/es/development/releases.mdx).

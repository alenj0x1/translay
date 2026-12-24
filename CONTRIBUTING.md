# Contributing

English | [Español](CONTRIBUTING.es.md) <!-- language-guard: ok -->

1. Turn on the checks (once per clone):

   ```sh
   git config core.hooksPath .githooks
   git config commit.template .gitmessage
   ```

2. **Everything in the code is in English**: names, comments, texts, logs and commit messages. A text people see goes through `t()` (`i18n.t()` in Python) with its English text, and its translations go in `web/i18n/es.json` and `web/i18n/pt.json`. `python tools/i18n.py --check` says what is missing, and the hook stops a commit with text in Spanish outside its place. More in [Languages](docs/src/content/docs/how-it-works/languages.mdx).

3. Messages follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), with a body that details each change:

   ```
   feat(queue): prioritize from the card
   fix(voice): stop trimming reference clips
   docs(api): add an export example
   ```

   Types: `feat` `fix` `perf` `refactor` `style` `docs` `test` `build` `ci` `chore` `revert`. Details in [Commit convention](docs/src/content/docs/development/commits.mdx).

4. The documentation changes in the same commit as the code: the matching page in `docs/` (in English and in `es/`) and a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md) and in the same section of [CHANGELOG.es.md](CHANGELOG.es.md). If you don't write Spanish, say so in the pull request and we add it. The hook rejects a `feat`, `fix` or `perf` that touches the app without that. See [Keeping the documentation up to date](docs/src/content/docs/development/docs.mdx).

5. Before proposing the change:

   ```sh
   python -m pytest tests
   cd docs && npm run build
   ```

To release a version: [Releases](docs/src/content/docs/development/releases.mdx).

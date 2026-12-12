# Translating the README and homepage

The [English README](../../README.md) is the full reference. Each translated README covers installation, daily use, privacy, compatibility, building from source and contributing. Keep the translated guides concise and link to the English reference for detailed tables and credits.

1. Edit your language in [i18n](i18n/). Keep the locale code, keys, card order and link targets intact. Use the language’s own name in the switcher.
2. Run `python scripts/readme_locales.py` from the repository root. The script reuses the English badges, animation, extension links and build commands.
3. Run `python scripts/readme_locales.py --check` and preview the Markdown. Check the language links in both directions and verify that local assets load.
4. Include the JSON and generated Markdown in the same change.

## Website maintainers

With the website checked out in `website/`, run `python scripts/readme_locales.py --website website` to refresh its translation data too. Add `--check` to verify both repositories without writing files. The website builds from its own copy of the JSON, so no second checkout is needed during deployment.

For a new language, add its code to `CODES` in the generator. Match the desktop locale code and use the lowercase form for the website path. Check the download warning, privacy notes and VPN fallback wording with a fluent reader before publication.

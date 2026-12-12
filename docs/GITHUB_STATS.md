# MossDL GitHub statistics

GitHub’s [traffic dashboard](https://github.com/alecvs3/MossDL/graphs/traffic) shows views, clones, and leading referrers for the last 14 days. Maintainers can archive that data with `python scripts/github_stats.py` using a GitHub CLI login with repository traffic access. The script writes a private Markdown report and daily JSON snapshots under `scratch/github-stats/`.

The report tracks stars, forks, views, clones, referrals, popular paths, and download counts by release and asset. Installer counts include `.exe` and `.msi` assets. The README’s release downloads badge includes all uploaded release assets. Both counts can include repeat downloads, and the EXE count can include automatic updates. GitHub does not provide installer download counts by referrer.

Use a [tagged link to GitHub](https://mossdownloader.com/go/reddit) when sharing MossDL on Reddit. Other available labels include `hacker-news`, `alternativeto`, `discord`, `youtube`, `bluesky`, `mastodon`, `x`, and `newsletter`. Tagged links count redirects to GitHub. Browsers and link-preview services can still make requests that look like clicks.

Run `python scripts/github_stats.py --include-campaigns` to include those counts in the report when the MossDL website checkout and its authenticated Wrangler CLI are available. Keep reports and snapshots in the ignored directory. GitHub’s rolling referrer and path snapshots overlap, so use each snapshot as a ranking for its window.

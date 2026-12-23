# GitHub repository insight metrics

## Data sources

| Field | GitHub source | Important limitation |
| --- | --- | --- |
| Repository snapshot | REST `GET /repos/{owner}/{repo}` | Current state, not historical growth |
| Views | REST `GET /repos/{owner}/{repo}/traffic/views` | Rolling 14 days; push access required |
| Clones | REST `GET /repos/{owner}/{repo}/traffic/clones` | Rolling 14 days; push access required |
| Referrers | REST `GET /repos/{owner}/{repo}/traffic/popular/referrers` | Top sources only; push access required |
| Popular paths | REST `GET /repos/{owner}/{repo}/traffic/popular/paths` | Top paths only; push access required |
| Star events | GraphQL `Repository.stargazers` | Recent events are paged backward until the window is covered |
| Latest release | REST `GET /repos/{owner}/{repo}/releases/latest` | Missing when no published release exists |

GitHub Traffic timestamps are UTC. Always show the window dates from the snapshot rather than saying only “recently.”

## Metric meaning

- **Views:** Page loads in the repository. Repeated visits count.
- **Unique visitors:** GitHub's deduplicated visitor estimate for the whole traffic window.
- **Clones:** Clone operations. Repeated clones can count more than once.
- **Unique cloners:** GitHub's deduplicated cloner estimate for the whole traffic window.
- **Stars:** Lightweight interest or bookmarking, not proof of installation or continued usage.
- **Referrers:** Known inbound sources. Direct, privacy-restricted, app, and unclassified traffic may be absent.
- **Popular paths:** Repository pages people opened, useful for detecting demand for README translations, releases, issues, or documentation.

Do not add daily `uniques` values. A person can appear on multiple days, so their sum overstates the window total. Use the top-level `uniques` returned by GitHub.

## Interpretation

Use multiple signals together:

- High views plus low clones can indicate curiosity without enough onboarding confidence.
- Rising clones alongside stars is a stronger usage-intent signal than stars alone.
- Search growth suggests durable discoverability; social or community spikes may decay faster.
- A translated README ranking among popular paths is evidence of language demand.
- GitHub-internal traffic rising after Trending is consistent with Trending exposure, but is not causal proof by itself.
- Release-page traffic after a release can indicate packaging or installation interest.

Ratios such as stars/views, clones/views, or unique cloners/visitors are directional proxies only. Their numerators and denominators are measured differently and may not represent the same people.

## Missing data

Classify missing traffic as one of:

- `available`: GitHub returned traffic data, including legitimate zeros.
- `unavailable`: the token lacks push access or GitHub rejected the endpoint.
- `incomplete`: one or more optional endpoints failed while other traffic endpoints worked.

Never silently replace unavailable values with zero. Include the collector warning in the report when it affects the conclusion.

## Historical monitoring

GitHub does not retain Traffic API history for long-term analysis. For a durable trend line, run the collector daily and store snapshots using a stable repository key and ISO date. When snapshots overlap, prefer the newest snapshot for each UTC day.

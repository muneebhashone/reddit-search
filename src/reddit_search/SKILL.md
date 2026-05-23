---
name: reddit-search
description: Use when researching Reddit — finding what's trending in a niche, mining pain points or unmet needs for SaaS ideas, digging into a subreddit's recent discussions, or comprehending a specific post's comment thread. Triggers on phrases like "what's trending on Reddit", "what are people complaining about", "find Reddit posts about X", "research <topic> on Reddit", "dig into r/<sub>", "what problems do people have with Y".
---

# reddit-search

A local CLI that wraps Reddit's public JSON API. Use it instead of WebFetch / WebSearch for any Reddit research — it handles rate limits, paginates correctly, normalizes Reddit's wrapped JSON, surfaces things the public API can't return (load-more stubs), and caches aggressively so a research session doesn't burn tokens or requests re-fetching the same data.

All commands emit a single JSON object to **stdout**. Errors emit a structured JSON envelope to **stderr** with a non-zero exit code. Default output is compact; pass `--pretty` to indent for human reading.

## When to use this skill

Trigger on any of:

- "What's trending in `<niche>`" → `trending` or `research`
- "What problems do people have with `<topic>`" / SaaS discovery → `pain-points --topic`
- "Find Reddit discussions / posts about `<topic>`" → `search` or `research`
- "Summarize the conversation on `<post URL>`" → `post`
- "What's hot in r/`<sub>` right now" → `trending r/<sub>` or `subreddit <sub> --sort hot`
- "Which subreddits cover `<topic>`?" → `discover`
- "Who is u/`<user>` and what do they post?" → `user`

## Command surface (quick reference)

| Command | Use it when |
|---|---|
| `search <query>` | You have a specific search query. Site-wide or `--subreddit <sub>` scoped. |
| `subreddit <name>` | You already know the subreddit; want hot/new/top/rising/controversial posts. |
| `post <id-or-url>` | You have a specific post; want body + comment tree. |
| `comments <id-or-url>` | Same as `post` but you only need the comments. |
| `user <name>` | You want a user's profile + recent posts/comments. |
| `about <subreddit>` | You want subreddit metadata, rules, subscriber count. |
| `discover <topic>` | You don't know which subreddits cover the topic. |
| `trending [<sub>]` | "What's hot right now" — velocity-sorted (engagement/min). |
| `research <topic>` | Open-ended topic across multiple subs. One call, aggregated. |
| `pain-points <sub \| --topic>` | Find posts/comments matching pain-language patterns. |
| `cache <stats\|clear\|info>` | Manage the on-disk cache. |
| `skill [<doc>]` | Print this SKILL.md or a reference doc to stdout. |

## Global flags (must come BEFORE the subcommand)

```
reddit-search [GLOBAL FLAGS] <subcommand> [SUBCOMMAND FLAGS] [ARGS]
```

| Flag | Effect |
|---|---|
| `--pretty` | Pretty-print JSON with 2-space indent. Use for human display only — wastes tokens otherwise. |
| `--no-cache` | Skip the on-disk cache for this call (force-refresh). |
| `-v` / `--verbose` | Log cache hits and HTTP activity to stderr. Useful for debugging. |
| `--version` | Print version and exit. |

## Output envelope (success)

Every command returns one JSON object. Top-level shape:

```json
{
  "command": "<name>",
  "query": { "...echo of the resolved query params..." },
  "results": [ /* primary array of items */ ],
  "pagination": { "after": "t3_abc", "count": 25, "has_more": true },
  "warnings": [ /* strings; e.g. expandable comment stubs */ ]
}
```

`post` / `comments` add `post`, `comments` (tree), and `comment_stats` (including any `expandable_stubs` — see Gotchas). `research` adds `subreddits_searched`, `discovered_subreddits`, `comments_for_top`, and `stats`. `trending` adds `velocity` per result and `stats`. `pain-points` adds `comment_matches` (when `--include-comments`) and a `note` field.

## Error envelope (failure)

To stderr, exit code non-zero:

```json
{ "error": { "type": "rate_limited", "message": "...", "hint": "...", "retry_after": 60 } }
```

Error types and exit codes:

| `type` | Exit | Recovery |
|---|---|---|
| `bad_request` | 1 | Fix the flag/argument per the message. |
| `rate_limited` | 2 | Wait 30–60s. The CLI auto-throttles, but bursts still trigger this. |
| `not_found` | 3 | Verify the subreddit/post/user name. Reddit returns 404 for removed/private. |
| `network` | 4 | Transient. Retry. Reduce concurrency for `research` if persistent. |
| `parse` | 5 | Reddit may be serving an interstitial. Retry shortly. |
| `cache` | 6 | Run `reddit-search cache clear`. |

## Recommended research flows

### Flow A — "What's happening with `<topic>`?" (broad)

```bash
# Step 1: discover the relevant subreddits (cheap, cached 24h)
reddit-search discover "<topic>" --limit 8

# Step 2: do the aggregated research call. One command, ~5-15s.
reddit-search research "<topic>" --max-subs 5 --posts-per-sub 10 --time month --pretty

# Step 3: for the most interesting hits, fetch the discussion:
reddit-search post <id> --comment-limit 30
```

`research` runs discover + per-sub search + sitewide search concurrently. The output's `results` array is deduplicated and ranked. Use `--rank-by velocity` to favor currently-rising threads, or `--rank-by comments` to favor conversation-heavy posts.

### Flow B — "What problems do people have with `<X>`?" (SaaS pain discovery)

```bash
reddit-search pain-points --topic "<X>" --time month --limit 50 --include-comments --pretty
```

This pulls candidate posts from discovered subs + sitewide search, then filters by a curated regex of pain language ("I wish", "frustrating", "why is there no", "tired of", "looking for", etc.). Each match includes a `pain_matches` array listing which patterns hit. **The CLI does not classify semantically — that is your job.** Read the matched text and group by complaint vs feature request vs money objection vs question.

### Flow C — "What's trending in r/`<sub>` right now?"

```bash
reddit-search trending r/<sub> --window 6h --limit 20
```

Fetches /new (up to 200 posts) and /rising, filters to the window, scores each post by `(score + 2*comments) / age_minutes`, returns top N. Site-wide trending: omit the subreddit. Each result includes a `velocity` block (`age_minutes`, `score_per_minute`, `comments_per_minute`, `velocity`).

### Flow D — "What is the conversation in this thread saying?"

```bash
reddit-search post https://reddit.com/r/python/comments/abc123/title/ --comment-sort top --comment-limit 50
```

Returns post body + the comment tree. Check `comment_stats.expandable_stubs` — these are "load more" markers the public API can't expand. If `expandable_count` is large compared to `total_fetched`, you are seeing a partial picture; the agent should mention this when summarizing.

### Flow E — "Find recent posts about `<X>`" (precise)

```bash
reddit-search search "<X>" --time week --sort new --limit 50
# or scoped:
reddit-search search "<X>" --subreddit <sub> --time month --sort top
```

Reddit search syntax works in the query: `author:username`, `flair:"text"`, `site:example.com`. Combine: `"site:github.com llm benchmarks"`.

## Pipe to jq for filtering and summarization

```bash
# Titles only
reddit-search search "claude code" --limit 30 | jq -r '.results[].title'

# Top 5 posts by score from a research call
reddit-search research "mcp servers" --max-subs 5 | jq '.results | sort_by(-.score) | .[:5] | .[] | {title, subreddit, score, url_full}'

# Pain-point matches grouped by pattern
reddit-search pain-points r/saas --time month | jq '.results | group_by(.pain_matches[0]) | map({pattern: .[0].pain_matches[0], count: length})'
```

## Gotchas

- **Unauthenticated rate limit is ~60 req/min per IP.** The CLI auto-throttles to ~1 req/sec with jitter. If you fan out via shell loops, you'll exceed this — use `research` (built-in concurrency + pacing) instead. With OAuth, the floor drops to ~0.6 req/sec.
- **Pagination caps at ~1000 items per listing.** This is a Reddit hard limit, not a bug. `pagination.has_more` reflects whether Reddit returned an `after` cursor.
- **Comment stubs.** Unauth: `expandable_stubs` cannot be expanded — surface the count when summarizing. Authed: stubs auto-expand up to `--expand-limit` (default 200 hidden comments per call). Check `post.comment_stats.expanded_via_oauth` and `comment_stats.expand_limit_hit` to know how much of the thread you saw.
- **`pain-points` returns raw matches, not classifications.** The `pain_matches` field lists which regex patterns hit. Classify semantically yourself.
- **`research` uses async fan-out.** Default `--max-subs 5` finishes in ~10–15s. Raising it linearly increases runtime because of rate limit pacing.
- **Cache TTLs vary by endpoint.** `subreddit hot` = 5min, `post` = 1h, `discover` = 24h. Use `--no-cache` to force-refresh. Reddit data is stable enough that the cache is almost always the right call.
- **Default output is compact JSON.** Pass `--pretty` only when reading directly. Compact saves ~40% tokens.
- **The CLI uses `old.reddit.com`** — looser anti-bot WAF than `www.reddit.com`. Behavior is identical from the JSON perspective.
- **Reddit's NSFW filter is OFF by default for unauthenticated calls.** The CLI does not re-enable it except in `discover` where `--include-nsfw` defaults to false.
- **The `_source` field on `research` results** tells you which subreddit the post came from (or `"sitewide"`). Use it to assess subreddit diversity of the signal.
- **Empty results emit exit code 0** and a hint to stderr. Don't treat empty results as an error — check `results.length`.

## Token-cost tips

- Default to `--limit 10` to `--limit 25` unless you need more.
- `--include-comments` on `research` and `pain-points` can multiply output size 10×. Only use when you've already narrowed to a topic that matters.
- Pipe to `jq` to extract fields you actually need before reading the output.
- Cache hits cost zero tokens and zero requests — re-running the same query within TTL is free.

## Optional: OAuth for higher rate limits + full comments

The tool works fully unauthenticated. Adding OAuth unlocks:

- ~100 req/min (vs ~60) — `research`, `pain-points`, `trending` complete noticeably faster.
- Comment-stub auto-expansion — `post` / `comments` return full threads instead of `expandable_stubs` markers.

Two tiers, auto-detected by env vars + keyring at every invocation:

| Tier | Setup | Activates |
|---|---|---|
| 1. App-only | `REDDIT_CLIENT_ID` + `REDDIT_CLIENT_SECRET` env vars | rate-limit bump + stub expansion |
| 2. User-context | Tier 1 + `reddit-search auth login` (one-time browser flow) | + user endpoints, private subs the user belongs to |

Quick check & test:

```bash
reddit-search auth status          # which tier am I on right now
reddit-search auth test            # make one authenticated call to verify creds
reddit-search auth login           # browser flow for Tier 2 (interactive)
reddit-search auth logout          # delete the stored refresh token
```

When auth is active, every `post` / `comments` call automatically expands "load more" stubs up to `--expand-limit N` (default 200 hidden comments). Use `--no-expand` to keep stubs as-is. Output adds an `expansion` block with `{attempted, expanded_via_oauth, calls_made, expand_limit_hit}` and `comment_stats.expandable_stubs` shrinks (or empties).

Setup is one-time: create a Reddit "script" app at <https://www.reddit.com/prefs/apps>, paste `http://127.0.0.1:65010/callback` as the redirect URI, copy the client ID + secret into env vars. Full step-by-step in `reddit-search skill oauth-setup`.

## References (load on demand)

- `reddit-search skill api-quirks` — Reddit JSON shape, t1/t2/t3/t5 prefixes, Listing wrapper, more-stub semantics. Load this when you need to write custom `jq` over deeper structures or hit fields not in the normalized output.
- `reddit-search skill research-strategies` — Pre-built recipes for SaaS pain discovery, niche trend watching, opinion-leader tracking, and competitive-mention surveillance. Load this when planning a multi-step research session.
- `reddit-search skill oauth-setup` — Step-by-step setup for the optional OAuth tiers above. Load this when the user wants to enable auth, or when an `auth` command returns an error you need to interpret.

## Install

```bash
git clone git@github.com:muneebhashone/reddit-search.git && cd reddit-search
uv tool install .
# verify
reddit-search --version
reddit-search --help

# install this SKILL.md as a Claude Code skill
reddit-search skill > ~/.claude/skills/reddit-search.md
```

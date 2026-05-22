# Reddit research strategies (recipes)

Load this when planning a multi-step Reddit research session. Each recipe is a sequence of commands, the question it answers, and how to interpret the output.

## Recipe 1 — SaaS pain discovery (find unmet needs)

Question: *"What problems do people have around `<X>` that I could build a SaaS to solve?"*

```bash
# 1. Find the right communities (24h cache; cheap to run)
reddit-search discover "<X>" --limit 10

# 2. Pull pain-keyword matches across discovered subs + sitewide
reddit-search pain-points --topic "<X>" --time month --limit 60 --include-comments --pretty
```

Interpretation:
- `results[]` is matched POSTS sorted by score. Each has `pain_matches: ["wish", "frustrating", ...]` indicating which patterns hit.
- `comment_matches[]` is matched COMMENTS (only present with `--include-comments`). Comments are often a richer pain signal than posts — people vent in replies.
- Read each match. Group manually into: complaint (X is broken), feature request (need X to do Y), money talk (X is too expensive), workaround (currently using duct tape Z), abandoning (switched away from X).
- A *signal* is a recurring complaint across multiple unrelated authors. One person ranting ≠ a market.

Token tip: for the first scan, omit `--include-comments` (cheaper). Re-run with comments only after identifying a candidate topic worth digging into.

## Recipe 2 — Niche trend-watch (what's catching fire now)

Question: *"What's the hot/rising signal in r/`<sub>` over the last 6 hours?"*

```bash
reddit-search trending r/<sub> --window 6h --limit 20
```

Interpretation:
- `velocity.velocity` = `score_per_minute + 2*comments_per_minute`. Higher = more engagement per minute of age.
- For a slow-burning niche sub, drop `--min-score 5` to surface threads that wouldn't survive r/all.
- For r/all-style fast subs, raise `--min-score 100`.
- Sites of fresh content: filter to `velocity.age_minutes < 60` if you want truly new threads.

Run this on a cron or repeat every ~1h. Reddit's `new` endpoint changes constantly; cache TTL is 1 minute so re-runs stay fresh without re-fetching everything.

## Recipe 3 — Topic landscape (cross-subreddit picture)

Question: *"What is the Reddit conversation around `<topic>` in the last month?"*

```bash
reddit-search research "<topic>" \
  --max-subs 6 --posts-per-sub 12 \
  --time month --rank-by score \
  --include-sitewide --pretty
```

Interpretation:
- `subreddits_searched[]` lists the discovered subs (display names).
- `discovered_subreddits[]` includes their subscriber counts and descriptions — useful for understanding the community profile.
- `results[]` is the merged, deduplicated, ranked post list. Each post has `_source` = the subreddit it came from (or `"sitewide"`).
- `stats.per_source_counts` tells you which sub contributed most. If one sub dominates, your topic might be sub-specific rather than general.
- Re-run with `--rank-by velocity` if you care about fresh momentum vs all-time scores.
- Re-run with `--rank-by comments` if you care about discussion depth, not upvotes.

Follow-up: pick 3–5 high-signal posts from `results` and `reddit-search post <id>` each one. Look for:
- Repeated complaints (pain signal).
- "X but for Y" wishes (product idea signal).
- Tool/library mentions (competitive landscape signal).

## Recipe 4 — Thread deep-read

Question: *"What is the conversation on this specific post saying?"*

```bash
# Compact for parsing
reddit-search post <id-or-url> --comment-sort top --comment-limit 50 --comment-depth 5

# Heavy: pull all you can (slow, token-heavy)
reddit-search post <id-or-url> --full
```

Interpretation:
- `post` has the body. `selftext` is markdown; `url`/`url_full` is the link.
- `comments` is the tree. Each comment has `replies[]`.
- `comment_stats.expandable_stubs[]` — these are branches you can't expand without OAuth. If `expandable_count` > 0.2 * `total_fetched`, mention it in your summary ("this thread has ~N hidden replies").
- For threads >500 comments, `--comment-sort top` gives the highest signal-to-noise; `--comment-sort controversial` surfaces debate.

## Recipe 5 — Opinion-leader tracking

Question: *"What is u/`<name>` posting/commenting about recently?"*

```bash
reddit-search user <name> --type overview --sort new --limit 50
```

Interpretation:
- `profile` has karma, age, verified email status.
- `items[]` has both posts (`kind: "post"`) and comments (`kind: "comment"`) in chronological order.
- Use `--type submitted` for posts only, `--type comments` for comments only.
- `--sort top --time year` to find the user's most-engaged content.

## Recipe 6 — Competitive mention surveillance

Question: *"What are people saying about product/company `<X>` this week?"*

```bash
reddit-search search "<X>" --time week --sort new --limit 100
# or richer:
reddit-search research "<X>" --max-subs 5 --posts-per-sub 20 --time week --sort new --rank-by comments
```

Interpretation:
- Filter by sentiment in your own analysis: posts in r/<X> are usually positive (community); posts mentioning `<X>` in r/competitor or r/general are more candid.
- `sort=new` shows what's being said right now, not the top all-time.
- Use `--include-sitewide` (default on for `research`) to catch mentions in unrelated subs (often the most candid).

## Recipe 7 — Subreddit fitness check

Question: *"Is r/`<sub>` an active and welcoming community for `<topic>` posts?"*

```bash
reddit-search about <sub> --rules
reddit-search subreddit <sub> --sort new --limit 25
reddit-search subreddit <sub> --sort top --time week --limit 10
```

Interpretation:
- `about.subscribers` + `about.active_user_count` = community size. Ratio of active/total ≈ engagement.
- `about.submission_type` = `"link"` or `"self"` or `"any"` — what kind of post is allowed.
- Rules tell you which post types/topics get removed.
- Top-week posts show what the community actually rewards.
- New posts show whether the sub is alive (or a ghost town).

## Recipe 8 — "What problems are people asking about" mining

Question: *"What questions are people repeatedly asking in r/`<sub>`?"*

```bash
reddit-search pain-points r/<sub> --time month --limit 50
```

The `question` pattern in the pain-points regex catches posts starting with "how", "why", "where", "what", "is there", "does anyone", "has anyone". These are often the highest-signal "I would pay for a tool that does X" candidates.

Filter on the agent side: `jq '.results[] | select(.pain_matches | index("question") or index("looking for") or index("why is there no"))'`.

## Combining flows

Most real research sessions chain these. A typical SaaS-idea session:

1. **Recipe 1** to identify pain in a domain.
2. **Recipe 3** to map the broader conversation around the candidate topic.
3. **Recipe 4** on the top 5 posts from Recipe 3 to read the discussions.
4. **Recipe 7** on the dominant subs to assess whether you can post a "would you use this?" prompt without getting banned.

Total tokens for a full pass: ~10–40k depending on how many threads you deep-read.

## Anti-patterns

- **Don't shell-loop `subreddit` or `post` to fetch many things.** Use `research` — it has built-in concurrency and respects the rate limit.
- **Don't fetch `--full` unless you've already narrowed.** Comments can be 100KB+. Use `--comment-limit 50` first.
- **Don't rely on `pain-points` for classification.** It surfaces candidates; you classify.
- **Don't trust `score` blindly for fresh posts.** `score_hidden: true` returns 0 score during the first hour.
- **Don't ignore `expandable_stubs`.** If 80% of a thread is in stubs you can't expand, you're summarizing a small slice.

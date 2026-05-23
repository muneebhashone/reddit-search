# Reddit JSON API quirks (deep reference)

Load this when you need to write custom `jq` over Reddit JSON, debug a parsing surprise, or work with raw response fields that the CLI's normalizer doesn't surface.

## Fullnames (`tN_<id>` prefixes)

Every Reddit object has a "fullname": a stable, globally unique ID prefixed by its kind:

| Prefix | Kind |
|---|---|
| `t1_` | Comment |
| `t2_` | Account / user |
| `t3_` | Link / post |
| `t4_` | Message |
| `t5_` | Subreddit |
| `t6_` | Award |

In our normalized output:
- Posts: `id` is `"abc123"`, `fullname` is `"t3_abc123"`.
- Comments: same pattern with `t1_`.
- Subreddits: `name` is `"t5_2qh6e"` (rarely useful — prefer `display_name`).

## The `Listing` wrapper

Most listing endpoints return:

```json
{
  "kind": "Listing",
  "data": {
    "modhash": "",
    "dist": 25,
    "children": [
      { "kind": "t3", "data": { /* post fields */ } },
      ...
    ],
    "after": "t3_xyz",
    "before": null
  }
}
```

The CLI strips this to `{posts: [...], after, before}` (or `subreddits`, or `items` for mixed user listings).

## The post + comments endpoint

`/r/<sub>/comments/<id>.json` is special — it returns a **two-element array**:

```json
[
  { "kind": "Listing", "data": { "children": [{ "kind": "t3", "data": { ... } }] } },  // the post
  { "kind": "Listing", "data": { "children": [{ "kind": "t1" or "more", ... }] } }    // the comments
]
```

The CLI's `post` and `comments` commands unwrap this. If you fetch raw, account for the array.

## `MoreChildren` (load-more stubs)

When a comment tree exceeds Reddit's response limit, branches collapse to:

```json
{
  "kind": "more",
  "data": {
    "id": "abc",
    "name": "t1_abc",
    "parent_id": "t1_xyz",
    "depth": 4,
    "count": 42,
    "children": ["abc1", "abc2", ...]  // post IDs of the collapsed comments
  }
}
```

**Expanding these requires OAuth** (`/api/morechildren`). The CLI handles this automatically when authenticated:

- **Unauthenticated**: cannot expand. The CLI surfaces stubs in `comment_stats.expandable_stubs[]` so you know how many comments are hidden (`count`), where in the tree they live (`parent_id`, `depth`), and that the picture is incomplete. When summarizing, mention if `expandable_count` is meaningful (say, > 20% of `total_fetched`).
- **Authenticated** (Tier 1 or 2 - see `reddit-search skill oauth-setup`): the CLI auto-expands stubs via `POST /api/morechildren` up to `--expand-limit N` (default 200 hidden comments). It selects stubs greedily by descending `count`, batches each stub's `children_ids` into chunks of <=100 (Reddit's hard cap per call), splices the returned `t1` nodes back into the tree under their `parent_id`, and reports `comment_stats.expanded_via_oauth`, `comment_stats.expand_limit_hit`, plus an `expansion` block on the envelope. Stubs that didn't fit under the budget (or were newly returned inside the expansion response) remain in `expandable_stubs[]`.

## Edited / removed / deleted bodies

- Edited: `edited` is `false` if not edited, otherwise a UTC timestamp.
- Deleted by user: `body` or `selftext` is the literal string `"[deleted]"`, `author` is `"[deleted]"`.
- Removed by mods: `body` is `"[removed]"` and `removed_by_category` is set.

The CLI does not filter these — they're real signals (a removed post in r/saas might be a deleted complaint, still useful as a count).

## Time fields

- `created_utc`: UTC epoch seconds (float). Always present.
- `edited`: `false` OR UTC epoch seconds (float). Reddit's typing varies.
- The CLI does NOT convert these to ISO strings — agents can compare epochs directly with `date +%s`.

## Selftext vs URL

For text posts: `is_self: true`, `selftext` is the markdown body, `url` is just the permalink.
For link posts: `is_self: false`, `selftext` is empty, `url` is the external URL, and `domain` is the host.

Use `is_self` to branch behavior. Link posts often have higher engagement in the comments (people debate the link).

## Score quirks

- `score` is the displayed net score (upvotes minus downvotes, fuzzed).
- `ups` is the same in modern responses (Reddit no longer reports raw downvotes).
- `downs` is almost always 0 in JSON.
- `upvote_ratio` (0.0 – 1.0) is more useful than absolute score for quality.
- `score_hidden: true` on new posts within the first hour — display "—" rather than 0.

## `over_18`, `quarantine`, `archived`, `locked`

- `over_18`: NSFW flag. Search/discovery commands default to filtering these out.
- `quarantine`: subreddit-level flag; quarantined subs return reduced data.
- `archived`: older than ~6 months on most subs; cannot be voted on or commented.
- `locked`: comments closed on this post.

## Permalinks vs URLs

- `permalink` is the Reddit-relative path: `/r/python/comments/abc123/title/`.
- The CLI adds `url_full` = `"https://www.reddit.com" + permalink` for convenience.
- `url` on a post is the link the post points to (external for link posts, same as permalink for self posts).

## Subreddit metadata oddities

`/r/<sub>/about.json` returns the subreddit itself (not a listing):

```json
{ "kind": "t5", "data": { "subscribers": 123, ... } }
```

The CLI normalizes this to the unwrapped form. Useful fields:

- `subreddit_type`: `"public"`, `"restricted"`, `"private"`, `"archived"`, `"employees_only"`.
- `submission_type`: `"any"`, `"link"`, `"self"`, `"none"`.
- `over18`: NSFW community flag.
- `lang`: ISO lang code.

## User listings and mixed types

`/user/<name>/overview.json` returns a Listing with **both** `t1` and `t3` children. The CLI's `user --type overview` normalizes them into a unified `items` array where each row has `kind: "post"` or `kind: "comment"` plus the appropriate fields.

## Endpoint base

The CLI uses `old.reddit.com` (not `www.reddit.com`). The JSON response is identical, but Reddit's anti-bot WAF is materially more permissive on the old subdomain.

## raw_json=1

The CLI always appends `raw_json=1` to every request. This disables HTML entity encoding in returned text (so `&amp;` stays as `&` in bodies).

## Rate-limit headers

Reddit returns these on every response:

- `X-Ratelimit-Used` — requests used in the current window.
- `X-Ratelimit-Remaining` — requests left.
- `X-Ratelimit-Reset` — seconds until window resets.

The CLI does not emit these directly. With `-v`, you'll see 429 retries and pacing in stderr.

## Known-broken or auth-only endpoints

- `/api/morechildren` — expanding collapsed comment branches. **Requires OAuth.** The CLI exposes the stub metadata instead.
- `/api/info` for arbitrary fullname batches — works unauthenticated for short batches but is rate-limit-greedy. The CLI doesn't use it.
- `/r/<sub>/wiki/<page>.json` — works unauthenticated for public wikis. Not exposed in v1.
- `/api/v1/me` and anything `/api/v1/*` — auth-only.

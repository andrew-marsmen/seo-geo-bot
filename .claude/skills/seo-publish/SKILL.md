---
name: seo-publish
description: Publish a drafted Mars Men blog article to Shopify as an UNPUBLISHED draft via the Shopify connector. Converts a blog-copy draft to clean HTML, creates the article in draft state, and returns the admin link. Never publishes live without explicit confirmation. Use when the user says "publish the article", "push to Shopify", "put the draft on the blog", or names a drafted article to publish.
---

# Publish a draft article to Shopify (draft-only)

Takes a finished article (from the **blog-copy** skill, in `reports/drafts/<slug>.md`)
and creates it as an **unpublished draft** in the Shopify blog. A human reviews and
hits publish in Shopify admin. This skill NEVER sets a live/published state on its own.

Requires the **Shopify connector** (MCP). If it is not connected, say so and stop.

## Steps

1. **Pick the article.** Read `reports/drafts/<slug>.md`. A blog-copy file has two
   stages plus pre/post-flight blocks — publish the **Stage 2 rewrite** as the
   article body (that is the final copy). Strip everything that is not article prose:
   the `## STAGE 1` section, the ```pre-flight``` and ```post-flight``` code blocks,
   the "Internal links" / "Image ideas" planning lists. Keep the article body, the
   FAQ, and the FDA disclaimer.

2. **Compliance gate (hard stop if it fails).** Before pushing, confirm the body has
   **no em dashes**, uses "support" not "booster" (no medical cure/treat claims), and
   includes the FDA disclaimer if it makes ingredient claims. If anything fails, fix
   it in the draft first (or run the blog-copy skill again). Do not push non-compliant
   copy.

3. **Convert to HTML.** Markdown -> clean semantic HTML: `#`/`##` -> `<h1>`/`<h2>`,
   paragraphs -> `<p>`, lists -> `<ul>/<ol>`, the FAQ as `<h2>` + `<p>` pairs. No
   inline styles. Pull the `<h1>` text as the article **title** and the meta
   description (from the pre-flight block) as the **summary/excerpt**.

4. **Find the blog.** Use the Shopify connector to list blogs (GraphQL `blogs` query
   or the connector's shop tools) and choose the Mars Men blog (handle
   `mars-men-blog`). If unsure which blog, ask.

5. **Create as a DRAFT.** Use the connector's GraphQL mutation to create the article
   with a NOT-published state. Verify the exact current input shape first with the
   connector's schema/docs tools (API versions differ), then create with:
   - `blogId`, `title` (from H1), `handle` (the slug), `body` (the HTML),
     `summary` (meta description), `tags` (cluster + primary keyword),
     `author` (Mars Men team), and **published = false** (draft).
   Do NOT set a publish date or `isPublished: true`.

6. **Report back.** Return the created article's admin URL and confirm it is a draft.
   Tell the user: "Draft created in Shopify, not live. Review and publish from admin,
   or say 'publish it live' and I will flip it." Only flip to published on explicit
   confirmation.

## Guardrails
- Draft-only by default. Publishing live is a separate, explicit, confirmed action.
- Never invent product facts, prices, studies, or a logo — the article already passed
  blog-copy's checks; do not add claims here.
- Also mirror the pipeline status: after a successful draft, note it so the next
  `notion-sync` marks the item "draft"/"published".

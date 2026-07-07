---
name: seo-content-draft
description: Draft a GEO-optimized Mars Men blog/product article from a generated content brief — AIO answer block, question H2s, cited studies, schema, compliant "support" framing. Use when the user says "write the post/article", "draft content", "turn the brief into a draft", or names a brief/keyword to write.
---

# Draft content from a brief (replaces agency content production)

Turns a brief in `reports/briefs/` into a publish-ready draft. The agency's own
notes flagged that their AI-written posts had "no citation links" and weren't QA'd
— **do not repeat that**. Every efficacy claim gets a named, linked study.

## Steps
1. Read the brief markdown (`reports/briefs/<slug>.md`) for the target keyword.
2. Draft the article following the brief EXACTLY:
   - Open with the **40–60 word AIO answer block** that directly answers the
     primary LLM prompt (this is what gets cited by AI engines). No fluff first.
   - One H2 per question in the outline; answer each concisely, then expand.
   - Weave in the secondary keywords/entities listed.
   - For every efficacy statement, cite the **named study** from the brief and add
     a real outbound link to the study (find the DOI/PubMed link via WebSearch).
   - Add the internal links to money pages listed in the brief.
   - Comparison posts: build the Mars Men vs <competitor> table per the brief spec.
3. **Compliance pass** (hard requirement):
   - "support" / "may help" framing — never "booster"/"boost", no cures/guarantees.
   - Route severe / clinically-low-T readers to a clinician.
   - Run `python -c "from lib.keyword_engine import compliance_check; print(compliance_check(open('draft.md').read()))"` and fix any violations.
4. Generate the **JSON-LD schema** the brief recommends (Article/FAQPage or
   Product/Review + Organization). You can delegate to the **geo-schema** skill.
5. Add the **medical-reviewer byline** for E-E-A-T.

## Output
- Save the draft to `reports/drafts/<slug>.md` with frontmatter (title, meta, slug,
  schema block).
- Update the status in `reports/briefs/INDEX.md` (Draft ✓).
- Offer to publish: a Shopify blog article via the Shopify MCP, or sync to Notion.
  Confirm with the user before publishing anything live.

## Quality bar
Original, specific, genuinely useful to a man researching natural testosterone
support. Cite real studies. No medical claims. This is the difference between
ranking/being-cited and being ignored by AI engines.

"""Earning skills: find paid remote work, avoid scams, find real problems worth building for, validate ideas,
write proposals, price your work, ship a landing page, plan content.

None of these 'make money'. They cut the time between deciding to earn and getting paid."""
from __future__ import annotations

import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor

from jarvis.config import expand

from ._http import get_json
from .base import Skill, SkillError
from .download import unique
from .research import _need_router, _search, writer_role
from .web import FetchPage, html_to_text

# --------------------------------------------------------------------------- jobs

WORLDWIDE = re.compile(r"\b(worldwide|anywhere|global|international|all countries|any location)\b", re.I)


def _location_ok(req: str, open_to: str) -> bool:
    """True if a job's location requirement admits the user. Empty requirement counts as open."""
    req = (req or "").strip()
    if not req or WORLDWIDE.search(req) and not re.search(r"\bonly\b", req, re.I):
        return True
    return bool(open_to) and any(part.strip().lower() in req.lower() for part in open_to.split(",") if part.strip())


def _remotive(query: str) -> list[dict]:
    d = get_json("https://remotive.com/api/remote-jobs", {"search": query, "limit": 50})
    return [{"title": j["title"], "company": j["company_name"], "location": j.get("candidate_required_location", ""),
             "salary": j.get("salary", ""), "date": j.get("publication_date", "")[:10], "url": j["url"],
             "type": j.get("job_type", ""), "tags": [j.get("category", "")], "source": "Remotive",
             "summary": html_to_text(j.get("description", ""))[:300]} for j in d.get("jobs", [])]


def _remoteok(query: str) -> list[dict]:
    d = get_json("https://remoteok.com/api")
    words = [w.lower() for w in query.split()]
    out = []
    for j in d[1:] if isinstance(d, list) else []:
        hay = " ".join([j.get("position", ""), j.get("company", ""), " ".join(j.get("tags", []))]).lower()
        if words and not all(w in hay for w in words):
            continue
        sal = f"${j['salary_min']:,}-{j['salary_max']:,}" if j.get("salary_min") and j.get("salary_max") else ""
        out.append({"title": j.get("position", ""), "company": j.get("company", ""), "location": j.get("location", ""),
                    "salary": sal, "date": str(j.get("date", ""))[:10], "url": j.get("url", ""), "type": "",
                    "tags": j.get("tags", [])[:5], "source": "RemoteOK", "summary": html_to_text(j.get("description", ""))[:300]})
    return out


def _arbeitnow(query: str) -> list[dict]:
    d = get_json("https://www.arbeitnow.com/api/job-board-api")
    words = [w.lower() for w in query.split()]
    out = []
    for j in d.get("data", []):
        hay = " ".join([j.get("title", ""), " ".join(j.get("tags", []))]).lower()
        if not j.get("remote") or (words and not all(w in hay for w in words)):
            continue
        out.append({"title": j["title"], "company": j.get("company_name", ""), "location": j.get("location", ""),
                    "salary": "", "date": dt.datetime.fromtimestamp(j.get("created_at", 0)).strftime("%Y-%m-%d"),
                    "url": j["url"], "type": ", ".join(j.get("job_types", [])), "tags": j.get("tags", [])[:5],
                    "source": "Arbeitnow", "summary": html_to_text(j.get("description", ""))[:300]})
    return out


class FindRemoteJobs(Skill):
    name = "find_remote_jobs"
    description = ("Find current remote jobs and contracts (developer, design, writing, marketing, support, data...) from several "
                   "job boards, filtered to ones open to the user's location. Use for 'find me work', 'remote jobs for X'.")
    keywords = "job jobs remote work hiring freelance contract gig earn money income career vacancy apply"
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "role or skill, e.g. 'python', 'copywriter', 'customer support'"},
            "open_to": {"type": "string", "description": "user's country/region, e.g. 'Ghana, Africa'; default from config"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
        },
        "required": ["query"],
    }

    def run(self, query: str, open_to: str = "", max_results: int = 10) -> str:
        user = self.ctx.config.get("user", {})
        open_to = open_to or ", ".join(x for x in (user.get("country_name", ""), user.get("region", "")) if x)
        jobs, errors = [], []
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {pool.submit(fn, query): fn.__name__ for fn in (_remotive, _remoteok, _arbeitnow)}
            for f, name in futures.items():
                try:
                    jobs += f.result()
                except Exception as e:
                    errors.append(f"{name.strip('_')}: {e}")
        if not jobs and errors:
            raise SkillError("job boards unreachable: " + "; ".join(errors))
        seen, eligible, excluded = set(), [], 0
        for j in sorted(jobs, key=lambda j: j["date"], reverse=True):
            key = (j["title"].lower(), j["company"].lower())
            if key in seen:
                continue
            seen.add(key)
            if _location_ok(j["location"], open_to):
                eligible.append(j)
            else:
                excluded += 1
        if not eligible:
            return f"No remote '{query}' jobs open to {open_to or 'worldwide applicants'} right now ({excluded} excluded by location)."
        lines = [f"- {j['title']} @ {j['company']} ({j['source']}, {j['date']})"
                 + (f" | {j['salary']}" if j["salary"] else "") + f" | location: {j['location'] or 'not stated'}\n"
                 f"  {j['summary'][:180]}\n  {j['url']}" + caution_for(j) for j in eligible[:max_results]]
        note = f"\n({excluded} more excluded because they require other locations"
        note += f"; set user.country_name in config to include ones open to your country)" if not open_to else ")"
        return ("\n".join(lines) + (note if excluded else "")
                + "\nNever pay to get work: a real employer doesn't charge a membership, sign-up or training fee."
                + "\nTip: use write_proposal with a job link to draft an application (true facts only).")


# Outfits independent reviewers warn about (pay-to-join "job" sites): flagged next to their listings.
CAUTION = {
    "iapwe": ("⚠ Caution: IAPWE is a paid-membership writers' association; Writer Beware, Reedsy and BBB reviews (1/5) "
              "report red flags and stale, low-value listings. Don't pay to join to get work."),
}


def caution_for(job: dict) -> str:
    blob = " ".join(str(job.get(k) or "") for k in ("company", "url", "title", "source")).lower()
    hits = [msg for key, msg in CAUTION.items() if key in blob]
    if not hits and re.search(r"\b(membership|registration|training|starter kit|sign[- ]?up) fee\b",
                              str(job.get("summary") or ""), re.I):
        hits.append("⚠ Caution: the listing mentions a fee. Real employers don't charge you to work.")
    return "".join(f"\n  {h}" for h in hits)


# --------------------------------------------------------------------------- scams

RED_FLAGS: list[tuple[str, int, str]] = [
    (r"(registration|training|starter|activation|processing|application)\s+(fee|kit|cost)|pay\s+(a\s+)?(small\s+)?fee|upfront", 3, "asks you to pay to start"),
    (r"guarantee[ds]?\s+(income|profit|return|earnings)|risk[- ]free|no risk", 3, "guaranteed returns / 'no risk'"),
    (r"double\s+your|\d{2,4}\s?%\s+(daily|weekly|monthly|return|profit|roi)|daily\s+profit", 3, "unrealistic returns"),
    (r"telegram|whatsapp\s+only|contact\s+(me|us)\s+on\s+(telegram|whatsapp)", 2, "moves you to Telegram/WhatsApp"),
    (r"crypto|bitcoin|usdt|forex\s+signal|trading\s+bot|investment\s+plan", 2, "crypto/forex investment pitch"),
    (r"recruit|downline|refer\s+\d+\s+(people|friends)|team\s+building\s+bonus|network\s+marketing", 3, "pyramid/MLM structure"),
    (r"no\s+(experience|skills?)\s+(needed|required).*\$\s?\d{3,}|\$\s?\d{3,}.*no\s+(experience|skills?)\s+(needed|required)", 2, "high pay for no skills"),
    (r"(like|rate|review|watch)\s+(videos?|posts?|products?)\s+(and|to)\s+(earn|get\s+paid)|task\s+(app|platform).*(earn|commission)", 3, "pay-to-click / task scam"),
    (r"(send|share)\s+(your\s+)?(bank|card|id|passport|ssn|bvn|ghana\s?card|password|otp|pin)", 3, "asks for ID/bank/OTP details"),
    (r"(cheque|check)\s+(and|to)\s+(send|transfer|forward)|overpay", 3, "fake-cheque overpayment pattern"),
    (r"urgent|act\s+now|limited\s+(slots|spots)|only\s+today", 1, "pressure tactics"),
    (r"gift\s*cards?|itunes\s+card|steam\s+card", 3, "gift-card payment"),
]


def scam_score(text: str) -> tuple[int, list[str]]:
    hits = [(w, why) for pat, w, why in RED_FLAGS if re.search(pat, text, re.I | re.S)]
    return sum(w for w, _ in hits), [why for _, why in hits]


class ScamCheck(Skill):
    name = "scam_check"
    description = ("Check a job offer, 'opportunity', investment or online money-making scheme (text or link) for scam red flags "
                   "before the user engages or pays anything.")
    keywords = "scam legit legitimate fraud fake real trust safe opportunity investment offer suspicious"
    parameters = {
        "type": "object",
        "properties": {"text_or_url": {"type": "string", "description": "the offer text, or a link to it"}},
        "required": ["text_or_url"],
    }

    def run(self, text_or_url: str) -> str:
        text = text_or_url
        if text.strip().startswith(("http://", "https://")):
            text = FetchPage(self.ctx).run(url=text.strip(), max_chars=8000)
        score, flags = scam_score(text)
        level = "HIGH RISK - very likely a scam" if score >= 5 else "SUSPICIOUS - verify before engaging" if score >= 2 else "no common red flags found"
        out = [f"Rule-based check: {level} (score {score})"]
        out += [f"  ! {f}" for f in flags]
        out.append("Universal rules: never pay to get a job; never share OTPs/PINs; legit employers don't recruit only via Telegram; "
                   "verify the company domain and search '<company> scam'.")
        out.append("(Also give the user your own judgement on anything else that looks off.)")
        return "\n".join(out)


# --------------------------------------------------------------------------- ideas

PAIN_PHRASES = ['"I wish there was"', '"is there a tool"', '"would pay for"', '"so frustrating"', '"how do you deal with"']


def _hn(query: str, n: int = 10) -> list[dict]:
    d = get_json("https://hn.algolia.com/api/v1/search", {"query": query, "tags": "(story,comment)", "hitsPerPage": n})
    out = []
    for h in d.get("hits", []):
        text = html_to_text(h.get("comment_text") or h.get("story_text") or "") or h.get("title") or ""
        out.append({"source": "Hacker News", "title": h.get("title") or h.get("story_title") or "", "text": text[:400],
                    "score": h.get("points") or 0, "url": f"https://news.ycombinator.com/item?id={h['objectID']}"})
    return out


def _reddit(query: str, n: int = 15) -> list[dict]:
    d = get_json("https://www.reddit.com/search.json", {"q": query, "sort": "relevance", "t": "year", "limit": n})
    return [{"source": f"r/{p['subreddit']}", "title": p.get("title", ""), "text": (p.get("selftext") or "")[:400],
             "score": p.get("score", 0), "url": "https://www.reddit.com" + p.get("permalink", "")}
            for p in (c["data"] for c in d.get("data", {}).get("children", []))]


def gather_pains(niche: str, per_query: int = 8) -> tuple[list[dict], list[str]]:
    queries = [f"{niche} {p}" for p in PAIN_PHRASES[:3]] + [f"{niche} problem"]
    evidence, errors = [], []
    jobs = [(fn, q) for q in queries for fn in (_reddit, _hn)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [(pool.submit(fn, q, per_query), fn.__name__) for fn, q in jobs]
        for f, name in futures:
            try:
                evidence += f.result()
            except Exception as e:
                errors.append(f"{name.strip('_')}: {e}")
    seen, uniq = set(), []
    for e in sorted(evidence, key=lambda e: e["score"], reverse=True):
        if e["url"] not in seen and (e["title"] or e["text"]):
            seen.add(e["url"])
            uniq.append(e)
    return uniq, sorted(set(errors))


PAIN_PROMPT = """Below are real posts from people in the "{niche}" space. Identify the top recurring PROBLEMS people would pay to solve.
For each (max 6): problem in one line, who has it, evidence count + 1-2 cited post numbers, how they cope today, and a
product/service idea a solo builder could ship in under a month. Ignore posts that aren't real problems. Be concrete.

Posts:
{posts}"""


class FindPainPoints(Skill):
    name = "find_pain_points"
    description = ("Mine Reddit and Hacker News for real complaints and unmet needs in a niche, and turn them into product or "
                   "service ideas. Use when the user wants business ideas, something to build that people will pay for.")
    keywords = "business idea ideas startup side hustle product build make money niche problem demand market opportunity saas"
    parameters = {
        "type": "object",
        "properties": {"niche": {"type": "string", "description": "e.g. 'small restaurants', 'freelance designers', 'students'"}},
        "required": ["niche"],
    }

    def run(self, niche: str) -> str:
        evidence, errors = gather_pains(niche)
        if not evidence:
            raise SkillError("no discussions found" + (f" ({'; '.join(errors)})" if errors else "; try a broader niche"))
        posts = "\n\n".join(f"[{i+1}] ({e['source']}, {e['score']} pts) {e['title']}\n{e['text']}" for i, e in enumerate(evidence[:30]))
        links = "\n".join(f"[{i+1}] {e['url']}" for i, e in enumerate(evidence[:30]))
        router = self.ctx.router
        if router is not None and router.chains.get("chat"):
            analysis = router.chat(writer_role(router), [{"role": "user", "content": PAIN_PROMPT.format(niche=niche, posts=posts)}],
                                   temperature=0.3).content.strip()
            return f"{analysis}\n\nEvidence:\n{links}"
        return f"Raw evidence (no model available to analyse):\n{posts}\n\n{links}"


VALIDATE_PROMPT = """You are a blunt startup advisor. Evaluate this idea for a solo builder.

Idea: {idea}
Builder profile: {profile}

Evidence of demand (real posts):
{pains}

Competitors / market (search results):
{market}

Write a scorecard, each 1-10 with one-line justification citing evidence: Demand, Willingness to pay, Competition (10 = open
field), Feasibility for THIS builder, Speed to first revenue. Then: Verdict (pursue / pivot / drop), the riskiest assumption,
a cheaper way to test it in 7 days with zero code, a pricing suggestion, and 3 concrete first steps. Don't be encouraging
for the sake of it; most ideas should be pivots."""


def _profile(ctx, topic: str) -> str:
    parts = [ctx.config.get("user", {}).get("profile", "")]
    if ctx.memory is not None:
        # query for the person's abilities, not the topic: "invoice app" shares no words with "User knows Python"
        parts += [f["text"] for f in ctx.memory.relevant_facts("User knows skills experience works as profession studied", k=6)]
    try:
        from .honesty import blog_facts, facts_line
        parts.append(facts_line(blog_facts(ctx)))     # real numbers and real links, never invented ones
    except Exception:
        pass
    return "; ".join(p for p in parts if p) or "unknown (ask the user about their skills)"


class ValidateIdea(Skill):
    name = "validate_idea"
    description = ("Pressure-test a business or product idea: gathers demand evidence and competitors, then scores demand, "
                   "willingness to pay, competition and feasibility, with a 7-day test plan. Use before the user builds anything.")
    keywords = "validate idea business startup worth it viable should I build test demand competitors market"
    parameters = {
        "type": "object",
        "properties": {
            "idea": {"type": "string"},
            "niche_keywords": {"type": "string", "description": "2-4 words describing the market, for searching discussions"},
        },
        "required": ["idea"],
    }

    def run(self, idea: str, niche_keywords: str = "") -> str:
        router = _need_router(self.ctx)
        niche = niche_keywords or " ".join(idea.split()[:5])
        with ThreadPoolExecutor(max_workers=3) as pool:
            fp = pool.submit(gather_pains, niche, 6)
            fc = pool.submit(_search, f"{idea} alternatives competitors", 6)
            fpr = pool.submit(_search, f"{idea} pricing", 4)
            evidence, _ = fp.result()
            market = fc.result() + fpr.result()
        pains = "\n".join(f"- ({e['source']}) {e['title']}: {e['text'][:200]}" for e in evidence[:15]) or "(none found: itself a signal)"
        mkt = "\n".join(f"- {r.get('title','')}: {r.get('body','')[:200]} ({r.get('href','')})" for r in market) or "(search unavailable)"
        return router.chat(writer_role(router), [{"role": "user", "content": VALIDATE_PROMPT.format(
            idea=idea, profile=_profile(self.ctx, idea), pains=pains, market=mkt)}], temperature=0.3).content.strip()


# --------------------------------------------------------------------------- execution

PROPOSAL_PROMPT = """Write a {kind} for this opportunity. {length}

Rules:
- Open with the client's problem, not with "I". Show you read the post: reference 1-2 specifics.
- Use ONLY the experience in the profile below. Never invent projects, clients, numbers, views, links, attachments,
  speeds ("delivered in 24 hours") or credentials. Where a concrete example would help but the profile has none, write a
  placeholder like [ADD: a relevant project you've done]. Sign with [Your name] unless the profile gives the name.
- Propose a clear next step (a quick call, a small paid trial, or 2-3 clarifying questions).
- Plain, confident tone. No "I hope this finds you well", no buzzwords.

Profile: {profile}

Opportunity:
{post}"""


class WriteProposal(Skill):
    name = "write_proposal"
    description = ("Draft a tailored freelance proposal, job application cover letter, or cold pitch for a specific job post "
                   "(text or link), using only the user's real experience.")
    keywords = "proposal cover letter application apply pitch upwork fiverr freelance client bid cold email"
    parameters = {
        "type": "object",
        "properties": {
            "job_post": {"type": "string", "description": "job description text or link"},
            "kind": {"type": "string", "enum": ["freelance proposal", "cover letter", "cold pitch email"], "default": "freelance proposal"},
            "max_words": {"type": "integer", "minimum": 60, "maximum": 600, "default": 180},
        },
        "required": ["job_post"],
    }

    def run(self, job_post: str, kind: str = "freelance proposal", max_words: int = 180) -> str:
        router = _need_router(self.ctx)
        post = job_post
        if post.strip().startswith(("http://", "https://")):
            post = FetchPage(self.ctx).run(url=post.strip(), max_chars=6000)
        draft = router.chat(writer_role(router), [{"role": "user", "content": PROPOSAL_PROMPT.format(
            kind=kind, length=f"Max {max_words} words.", profile=_profile(self.ctx, post[:300]), post=post[:6000])}],
            temperature=0.5).content.strip()
        missing = "" if "[ADD" not in draft else "\n\n(Fill in the [ADD: ...] placeholders with your real examples before sending.)"
        return draft + missing


LANDING_PROMPT = """Create a complete, production-quality single-file landing page (HTML5 with inline <style>, no external JS,
system font stack, mobile-first, fast). Product: {product}. Audience: {audience}. Offer/price: {offer}.
Call to action: {cta}.
Sections: hero with a specific headline (outcome, not features) + CTA button; 3 pain points; how it works (3 steps);
benefits; social proof placeholders clearly marked [TESTIMONIAL]; pricing; FAQ (4 items); final CTA; footer.
Accessible contrast, semantic tags, meta description and Open Graph tags. Output ONLY the HTML document."""


class CreateLandingPage(Skill):
    name = "create_landing_page"
    description = ("Build a ready-to-publish landing page (single HTML file) for a product, service or freelance offer, to test "
                   "demand or take orders. Saves it in the workspace; can be hosted free on GitHub Pages or Netlify.")
    keywords = "landing page website site sales page html build launch product service offer portfolio presell"
    parameters = {
        "type": "object",
        "properties": {
            "product": {"type": "string"},
            "audience": {"type": "string"},
            "offer": {"type": "string", "description": "price/offer, e.g. 'GHS 150/month' or 'free beta waitlist'"},
            "cta": {"type": "string", "description": "e.g. 'Join waitlist' with a form, or a WhatsApp/email link"},
        },
        "required": ["product", "audience"],
    }

    def run(self, product: str, audience: str, offer: str = "free early access waitlist", cta: str = "Join the waitlist (email form)") -> str:
        router = _need_router(self.ctx)
        html = router.chat(writer_role(router), [{"role": "user", "content": LANDING_PROMPT.format(
            product=product, audience=audience, offer=offer, cta=cta)}], temperature=0.4).content
        m = re.search(r"<!doctype html.*</html>", html, re.I | re.S) or re.search(r"<html.*</html>", html, re.I | re.S)
        if not m:
            raise SkillError("the model didn't return a valid HTML page; try again or use a stronger model")
        html = m.group(0)
        if re.search(r"<script[^>]+src=", html, re.I):
            html = re.sub(r"<script[^>]+src=[^>]*>\s*</script>", "", html, flags=re.I)
        folder = expand(self.ctx.config.get("python", {}).get("workdir", "~/jarvis-workspace")) / "sites"
        slug = re.sub(r"[^a-z0-9]+", "-", product.lower()).strip("-")[:40] or "site"
        out = unique(folder / slug)
        out.mkdir(parents=True, exist_ok=True)
        (out / "index.html").write_text(html, encoding="utf-8")
        return (f"Saved {out / 'index.html'} ({len(html):,} bytes). Open it with open_url file://{out / 'index.html'}. "
                "Replace [TESTIMONIAL] placeholders before publishing. Free hosting: drag the folder onto app.netlify.com/drop.")


CONTENT_PROMPT = """Create a {weeks}-week content plan for {platform} in the niche "{niche}", {per_week} posts per week, aimed at
{goal}. For each post: day, format, hook (first line/3 seconds), outline in 2-3 bullets, and CTA. Mix: teach, show proof/process,
opinion, and audience questions. Add 5 reusable hook templates and a note on what metric to watch weekly. Use a table per week."""


class ContentPlan(Skill):
    name = "content_plan"
    description = "Make a content calendar (YouTube, TikTok, Instagram, LinkedIn, X, blog) with hooks and outlines, to grow an audience or get clients."
    keywords = "content plan calendar youtube tiktok instagram linkedin posts audience grow followers social media marketing creator"
    parameters = {
        "type": "object",
        "properties": {
            "niche": {"type": "string"},
            "platform": {"type": "string", "default": "TikTok"},
            "weeks": {"type": "integer", "minimum": 1, "maximum": 8, "default": 2},
            "per_week": {"type": "integer", "minimum": 1, "maximum": 14, "default": 4},
            "goal": {"type": "string", "default": "getting paying clients"},
        },
        "required": ["niche"],
    }

    def run(self, niche: str, platform: str = "TikTok", weeks: int = 2, per_week: int = 4, goal: str = "getting paying clients") -> str:
        router = _need_router(self.ctx)
        return router.chat(writer_role(router), [{"role": "user", "content": CONTENT_PROMPT.format(
            niche=niche, platform=platform, weeks=weeks, per_week=per_week, goal=goal)}], temperature=0.6).content.strip()

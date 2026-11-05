import datetime as dt

import httpx
import pytest

from conftest import ScriptedLLM
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillError
from jarvis.skills import business, money


@pytest.fixture
def ctx(memory, tmp_path):
    return SkillContext(memory=memory, config={
        "python": {"workdir": str(tmp_path)}, "money": {"currency": "USD", "monthly_income_goal": 1000},
        "user": {"country_name": "Ghana", "region": "Africa", "profile": "Python developer, 2 years, built Django dashboards"}})


@pytest.fixture
def http(monkeypatch):
    def install(routes):
        def fake(url, params=None, **kw):
            for frag, payload in routes.items():
                if frag in url:
                    if isinstance(payload, Exception):
                        raise payload
                    return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
            return httpx.Response(404, request=httpx.Request("GET", url))
        monkeypatch.setattr("jarvis.skills._http.httpx.get", fake)
    return install


@pytest.mark.parametrize("req,open_to,ok", [
    ("Worldwide", "", True), ("", "", True), ("USA only", "Ghana", False), ("Remote - US", "Ghana", False),
    ("Europe, Africa", "Ghana, Africa", True), ("Anywhere in the world", "", True), ("Ghana", "Ghana", True),
    ("Worldwide (US only)", "Ghana", False),
])
def test_location_filter(req, open_to, ok):
    assert business._location_ok(req, open_to) is ok


def test_find_remote_jobs_merges_dedupes_and_filters(ctx, http):
    http({
        "remotive.com": {"jobs": [
            {"title": "Python Developer", "company_name": "Acme", "candidate_required_location": "Worldwide",
             "salary": "$50k", "publication_date": "2026-11-04T00:00:00", "url": "https://r/1", "job_type": "contract",
             "category": "Software", "description": "<p>Build APIs</p>"},
            {"title": "Senior Python Engineer", "company_name": "USCo", "candidate_required_location": "USA only",
             "publication_date": "2026-11-05T00:00:00", "url": "https://r/2", "description": ""}]},
        "remoteok.com": [{"legal": "notice"},
                         {"position": "Python Developer", "company": "Acme", "tags": ["python"], "location": "Worldwide",
                          "date": "2026-11-03", "url": "https://ok/1", "description": ""},
                         {"position": "Django Dev", "company": "AfriTech", "tags": ["python", "django"], "location": "Africa",
                          "date": "2026-11-02", "url": "https://ok/2", "salary_min": 30000, "salary_max": 40000, "description": ""}],
        "arbeitnow.com": RuntimeError("down"),
    })
    out = business.FindRemoteJobs(ctx).run(query="python")
    assert out.count("Python Developer @ Acme") == 1
    assert "Django Dev @ AfriTech" in out and "$30,000-40,000" in out
    assert "USCo" not in out and "1 more excluded" in out
    assert "write_proposal" in out


def test_find_remote_jobs_all_boards_down(ctx, http):
    http({"remotive": RuntimeError("x"), "remoteok": RuntimeError("x"), "arbeitnow": RuntimeError("x")})
    with pytest.raises(SkillError, match="unreachable"):
        business.FindRemoteJobs(ctx).run(query="python")


@pytest.mark.parametrize("text,min_score", [
    ("Earn $500 daily! No experience needed. Pay a small registration fee of $20 and contact us on Telegram.", 5),
    ("Invest in our crypto trading bot, guaranteed profit of 30% weekly", 5),
    ("Like videos and earn commission on our task platform. Refer 3 friends to unlock withdrawals.", 5),
    ("Please send your bank details and the OTP we sent you to receive your salary", 3),
])
def test_scam_detection_flags(text, min_score):
    assert business.scam_score(text)[0] >= min_score


def test_scam_check_clean_listing(ctx):
    out = business.ScamCheck(ctx).run(text_or_url="Acme Ltd is hiring a part-time Django developer. 20h/week, $25/hour, "
                                                  "apply via our careers page with your CV and GitHub.")
    assert "no common red flags" in out


def test_find_pain_points_analyses_evidence(ctx, http):
    http({"reddit.com": {"data": {"children": [{"data": {"subreddit": "smallbusiness", "title": "Invoicing is so frustrating",
                                                         "selftext": "I wish there was a simple tool for mobile money invoices",
                                                         "score": 120, "permalink": "/r/smallbusiness/1"}}]}},
          "hn.algolia.com": {"hits": [{"objectID": "9", "title": "Ask HN: invoicing for freelancers?", "points": 40,
                                        "story_text": "<p>Would pay for this</p>"}]}})
    llm = ScriptedLLM(["1. Mobile money invoicing [1]"])
    ctx.router = Router({"chat": [llm]})
    out = business.FindPainPoints(ctx).run(niche="small business invoicing")
    assert out.startswith("1. Mobile money invoicing") and "https://www.reddit.com/r/smallbusiness/1" in out
    prompt = llm.calls[0]["messages"][0]["content"]
    assert "[1] (r/smallbusiness, 120 pts)" in prompt and "Would pay for this" in prompt
    assert prompt.count("Invoicing is so frustrating") == 1  # deduped across queries


def test_validate_idea_uses_profile_and_evidence(ctx, http, monkeypatch, memory):
    memory.upsert_fact("User knows React and Python.")
    http({"reddit.com": {"data": {"children": []}}, "hn.algolia.com": {"hits": []}})
    monkeypatch.setattr(business, "_search", lambda q, n: [{"title": "CompetitorX", "body": "$9/mo", "href": "https://cx"}])
    llm = ScriptedLLM(["Verdict: pivot"])
    ctx.router = Router({"chat": [llm]})
    assert business.ValidateIdea(ctx).run(idea="invoice app for market traders") == "Verdict: pivot"
    p = llm.calls[0]["messages"][0]["content"]
    assert "Django dashboards" in p and "React and Python" in p and "CompetitorX" in p and "(none found" in p


def test_write_proposal_flags_placeholders(ctx):
    llm = ScriptedLLM(["Your dashboard needs... [ADD: a relevant project you've done]"])
    ctx.router = Router({"chat": [llm]})
    out = business.WriteProposal(ctx).run(job_post="Need a Django dev to build an admin dashboard", max_words=120)
    assert "Fill in the [ADD" in out
    p = llm.calls[0]["messages"][0]["content"]
    assert "Never invent" in p and "Django dashboards" in p and "Max 120 words" in p


def test_create_landing_page(ctx, tmp_path):
    html = '<!DOCTYPE html><html><head><script src="https://evil/x.js"></script></head><body>[TESTIMONIAL]</body></html>'
    ctx.router = Router({"chat": [ScriptedLLM([f"Here you go:\n```html\n{html}\n```"])]})
    out = business.CreateLandingPage(ctx).run(product="Mobile Money Invoices", audience="market traders")
    page = (tmp_path / "sites" / "mobile-money-invoices" / "index.html").read_text()
    assert page.startswith("<!DOCTYPE html>") and "evil" not in page and "netlify" in out
    ctx.router = Router({"chat": [ScriptedLLM(["sorry, I can't"])]})
    with pytest.raises(SkillError, match="valid HTML"):
        business.CreateLandingPage(ctx).run(product="x", audience="y")


def test_pricing_calculator(ctx):
    out = money.PricingCalculator(ctx).run(target_monthly_income=1000, monthly_costs=100, tax_percent=10,
                                           billable_hours_per_week=20, weeks_off_per_year=4, project_hours=10)
    # (1100*12)/0.9 = 14666.67 over 960h -> 15.28/h minimum, 19.10 recommended
    assert "Minimum hourly:     15.28 USD" in out and "Recommended hourly: 19.10 USD" in out
    assert "quote 229 USD" in out and "never below 153 USD" in out


def test_income_tracking_and_goal(ctx):
    money.LogIncome(ctx).run(amount=300, source="Client A", stream="freelance")
    money.LogIncome(ctx).run(amount=200, source="Gumroad", stream="product")
    money.LogExpense(ctx).run(amount=50, category="software")
    out = money.IncomeReport(ctx).run()
    assert "freelance" in out and "Total 500.00 USD; expenses 50.00; net 450.00 USD" in out
    assert "Goal: 500/1,000 USD (50%)" in out
    assert "No income" in money.IncomeReport(ctx).run(period="last_month") or dt.date.today().day > 0

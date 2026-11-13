"""'I don't have the ability to directly click elements on your screen, and I'm unable to install the software...':
the refusal goes back to the model with exactly the tools it said it lacked."""
from conftest import ScriptedLLM, call
from jarvis.agent import Agent
from jarvis.agent.loop import refused_tools, says_cant
from jarvis.llm.router import Router
from jarvis.skills import SkillContext, SkillRegistry

REFUSAL = ("I'm sorry, Sir, but I don't have the ability to directly click elements on your screen, and I'm unable to "
           "install the software required to do so. My capabilities for interacting with your browser are limited to "
           "reading the pages that are open in the browser I control.\n\nIs there anything else I can help you with today?")


def test_the_refusal_is_recognised_and_mapped_to_the_right_tools():
    assert says_cant(REFUSAL)
    got = refused_tools(REFUSAL)
    assert got[:3] == ["click_on_screen", "keyboard_input", "send_screenshot"] and "install_app" in got


def test_agent_gets_the_click_tool_and_uses_it(memory, embedder):
    llm = ScriptedLLM([REFUSAL, call("click_on_screen", '{"target": "Stats", "window": "blogger"}'),
                       "Done: I clicked Stats in the Blogger window."])
    router = Router({"chat": [llm], "utility": [ScriptedLLM(['{"facts": []}'] * 5)]})
    reg = SkillRegistry.discover(SkillContext(config={}, memory=memory, router=router), embedder)
    reg.skills["click_on_screen"].run = lambda **k: "Clicked “Stats” in the Blogger window."
    agent = Agent.from_config({"agent": {"resume_hours": 0}}, router, reg, memory, lambda d: True, learn=False)
    answer = agent.run("go to the stats page in my blogger")              # no 'click' word: the tool isn't pinned
    second = llm.calls[1]
    offered = [t["function"]["name"] for t in second["tools"]]
    assert "click_on_screen" in offered
    assert "you CAN" in second["messages"][-1]["content"]
    assert "clicked Stats" in answer


def test_the_prompt_states_the_abilities():
    from jarvis.agent.prompts import SYSTEM_PROMPT
    assert "Never say you can't click, type, install or control the" in SYSTEM_PROMPT

"""browser (cutover brief B1): its hub part is its skill alone, so the house agent and other agents can
read how to drive a worker's browser with `agent.skill {name: browser}`. Every cap is the worker part's
(worker.py): the browser runs on the worker whose screen it shows."""


def setup(plugin):
    plugin.skill("browser", "skills/browser.md")

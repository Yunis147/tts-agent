import pytest


def pytest_addoption(parser):
    parser.addoption("--mysql", action="store_true", help="run tests on a disposable MySQL server")
    parser.addoption("--live-provider", choices=("ollama", "gemini"), help="call the selected live model")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "mysql" in item.keywords and not config.getoption("--mysql"):
            item.add_marker(pytest.mark.skip(reason="use --mysql with a disposable MySQL server"))
        if "live_provider" in item.keywords and not config.getoption("--live-provider"):
            item.add_marker(pytest.mark.skip(reason="explicitly select a provider with --live-provider"))

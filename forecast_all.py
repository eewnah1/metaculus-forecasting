import argparse
import asyncio
import logging
import os
import sys
from typing import Literal

from bot_helpers import print_run_summary_banner, print_startup_banner, silence_noisy_dependencies

silence_noisy_dependencies()

from forecasting_tools import GeneralLlm, MetaculusClient


class TranswarpLlm(GeneralLlm):
    _api_call_semaphores = {}

    @classmethod
    def _api_call_semaphore(cls):
        loop = asyncio.get_running_loop()
        if loop not in cls._api_call_semaphores:
            cls._api_call_semaphores[loop] = asyncio.Semaphore(2)
        return cls._api_call_semaphores[loop]

    async def _mockable_direct_call_to_model(self, prompt):
        async with self._api_call_semaphore():
            return await super()._mockable_direct_call_to_model(prompt)

from main import FallTemplateBot2026
from market_data import build_market_appendix


class EnhancedFallTemplateBot(FallTemplateBot2026):
    _structure_output_validation_samples = 1

    async def run_research(self, question):
        research = await super().run_research(question)
        market_appendix = await asyncio.to_thread(
            build_market_appendix, question.question_text
        )
        if market_appendix:
            return market_appendix + "\n\nWeb search research:\n" + research
        return research

    async def summarize_research(self, question, research):
        marker = "\n\nWeb search research:\n"
        if research.startswith("Quantitative market data appendix") and marker in research:
            market_appendix, web_research = research.split(marker, 1)
            web_summary = await super().summarize_research(question, web_research)
            return market_appendix + "\n\nSummarized web research:\n" + web_summary
        return await super().summarize_research(question, research)


logger = logging.getLogger(__name__)

TRANSWARP_BASE_URL = "https://console.transwarp-cloud.com/tokenhub/v1"

BOT_TOURNAMENTS = [
    MetaculusClient.CURRENT_AI_COMPETITION_ID,
    MetaculusClient.CURRENT_MINIBENCH_ID,
]
MARKET_PULSE_TOURNAMENTS = [MetaculusClient.CURRENT_MARKET_PULSE_ID]
CUP_TOURNAMENTS = [MetaculusClient.CURRENT_METACULUS_CUP_ID]
LONGFORM_TOURNAMENTS = ["ACX2026", "climate"]

TOURNAMENT_URLS = {
    "futureeval": "https://www.metaculus.com/tournament/fall-futureeval-2026/",
    "market_pulse": "https://www.metaculus.com/tournament/market-pulse-26q4/",
    "cup": "https://www.metaculus.com/tournament/metaculus-cup-fall-2026/",
    "longform": "https://www.metaculus.com/tournaments/",
    "all": "https://www.metaculus.com/tournaments/",
    "test": "https://www.metaculus.com/tournament/bot-testing-area/",
}


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def transwarp_llm(
    model: str, *, temperature: float, timeout: int, max_tokens: int
) -> GeneralLlm:
    return TranswarpLlm(
        model=f"openai/{model}",
        api_key=require_env("TRANSWARP_TOKENHUB_API_KEY"),
        base_url=TRANSWARP_BASE_URL,
        temperature=temperature,
        timeout=timeout,
        allowed_tries=2,
        max_tokens=max_tokens,
        reasoning_effort="low",
    )


def make_llms() -> dict[str, GeneralLlm | str]:
    return {
        "default": transwarp_llm(
            "deepseek-v4.1-flash", temperature=0.25, timeout=180, max_tokens=6000
        ),
        "summarizer": transwarp_llm(
            "deepseek-v4.1-flash", temperature=0, timeout=120, max_tokens=2500
        ),
        "parser": transwarp_llm(
            "deepseek-v4.1-flash", temperature=0, timeout=120, max_tokens=2000
        ),
        "researcher": "keenable",
    }


def make_bot(token: str, *, skip_previous: bool) -> FallTemplateBot2026:
    return EnhancedFallTemplateBot(
        research_reports_per_question=1,
        predictions_per_research_report=3,
        use_research_summary_to_forecast=True,
        publish_reports_to_metaculus=True,
        folder_to_save_reports_to=None,
        skip_previously_forecasted_questions=skip_previous,
        extra_metadata_in_explanation=True,
        llms=make_llms(),
        metaculus_client=MetaculusClient(token=token),
    )


def forecast_in_mode(run_mode: str):
    if run_mode == "futureeval":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=True)
        tournament_ids = BOT_TOURNAMENTS
    elif run_mode == "market_pulse":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = MARKET_PULSE_TOURNAMENTS
    elif run_mode == "cup":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = CUP_TOURNAMENTS
    elif run_mode == "longform":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = LONGFORM_TOURNAMENTS
    elif run_mode == "all":
        return (
            forecast_in_mode("futureeval")
            + forecast_in_mode("market_pulse")
            + forecast_in_mode("cup")
            + forecast_in_mode("longform")
        )
    elif run_mode == "test":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = ["bot-testing-area"]
    else:
        raise ValueError(f"Unknown mode {run_mode}")

    reports = []
    for tournament_id in tournament_ids:
        reports.extend(
            asyncio.run(bot.forecast_on_tournament(tournament_id, return_exceptions=True))
        )
    return reports


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    parser = argparse.ArgumentParser(description="Forecast all active Metaculus tournaments")
    parser.add_argument(
        "--mode",
        choices=["futureeval", "market_pulse", "cup", "longform", "all", "test"],
        default="all",
    )
    args = parser.parse_args()
    run_mode: Literal[
        "futureeval", "market_pulse", "cup", "longform", "all", "test"
    ] = args.mode

    print_startup_banner(run_mode, will_publish=True)
    try:
        forecast_reports = forecast_in_mode(run_mode)
    except Exception as exc:
        print(f"❌  Setup failed: {exc}")
        sys.exit(1)

    from forecasting_tools import ForecastReport

    valid_count = sum(isinstance(report, ForecastReport) for report in forecast_reports)
    if valid_count == 0 and forecast_reports:
        exit_code = 1
    else:
        exit_code = 0
    print_run_summary_banner(
        forecast_reports,
        will_publish=True,
        tournament_url=TOURNAMENT_URLS.get(run_mode),
    )
    sys.exit(exit_code)

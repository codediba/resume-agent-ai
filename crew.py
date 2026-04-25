import os

from crewai import Agent, Crew, Process, Task
from crewai.project import CrewBase, agent, crew, task
from crewai_tools import SerperDevTool


def _resume_builder_tools() -> list[SerperDevTool]:
    """Serper web search when SERPER_API_KEY is set (see https://serper.dev)."""
    if os.getenv("SERPER_API_KEY", "").strip():
        return [SerperDevTool()]
    return []


@CrewBase
class ResumeBuilderCrew:
    """Phase 1: tailor, claim-check, humanize (outputs `tailored_resume.md` pre–ATS-align)."""

    agents_config = "config/agents.yaml"
    tasks_config = "config/tasks.yaml"

    @agent
    def resume_editor(self) -> Agent:
        return Agent(
            config=self.agents_config["resume_editor"],  # type: ignore[index]
            tools=_resume_builder_tools(),
            verbose=True,
        )

    @agent
    def fact_checker(self) -> Agent:
        return Agent(
            config=self.agents_config["fact_checker"],  # type: ignore[index]
            tools=_resume_builder_tools(),
            verbose=True,
        )

    @agent
    def correspondence_writer(self) -> Agent:
        return Agent(
            config=self.agents_config["correspondence_writer"],  # type: ignore[index]
            tools=_resume_builder_tools(),
            verbose=True,
        )

    @task
    def tailor_resume_task(self) -> Task:
        return Task(
            config=self.tasks_config["tailor_resume_task"],  # type: ignore[index]
        )

    @task
    def fact_check_task(self) -> Task:
        return Task(
            config=self.tasks_config["fact_check_task"],  # type: ignore[index]
            context=[self.tailor_resume_task()],
        )

    @task
    def humanize_resume_task(self) -> Task:
        return Task(
            config=self.tasks_config["humanize_resume_task"],  # type: ignore[index]
            context=[self.tailor_resume_task(), self.fact_check_task()],
        )

    @crew
    def crew(self) -> Crew:
        return Crew(
            agents=[
                self.resume_editor(),
                self.fact_checker(),
                self.correspondence_writer(),
            ],
            tasks=[
                self.tailor_resume_task(),
                self.fact_check_task(),
                self.humanize_resume_task(),
            ],
            process=Process.sequential,
            verbose=True,
        )


@CrewBase
class ResumeBuilderPhase2Crew:
    """Phase 2: ATS report, ATS-align resume, post-align claim check, cover letter, email."""

    agents_config = "config/agents.yaml"
    tasks_config = "config/tasks.yaml"

    @agent
    def resume_editor(self) -> Agent:
        return Agent(
            config=self.agents_config["resume_editor"],  # type: ignore[index]
            tools=_resume_builder_tools(),
            verbose=True,
        )

    @agent
    def fact_checker(self) -> Agent:
        return Agent(
            config=self.agents_config["fact_checker"],  # type: ignore[index]
            tools=_resume_builder_tools(),
            verbose=True,
        )

    @agent
    def correspondence_writer(self) -> Agent:
        return Agent(
            config=self.agents_config["correspondence_writer"],  # type: ignore[index]
            tools=_resume_builder_tools(),
            verbose=True,
        )

    @task
    def ats_report_task(self) -> Task:
        return Task(
            config=self.tasks_config["ats_report_task"],  # type: ignore[index]
        )

    @task
    def ats_align_resume_task(self) -> Task:
        return Task(
            config=self.tasks_config["ats_align_resume_task"],  # type: ignore[index]
            context=[self.ats_report_task()],
        )

    @task
    def fact_check_post_align_task(self) -> Task:
        return Task(
            config=self.tasks_config["fact_check_post_align_task"],  # type: ignore[index]
            context=[self.ats_align_resume_task()],
        )

    @task
    def cover_letter_task(self) -> Task:
        return Task(
            config=self.tasks_config["cover_letter_task"],  # type: ignore[index]
            context=[self.ats_align_resume_task(), self.fact_check_post_align_task()],
        )

    @task
    def recruiter_email_task(self) -> Task:
        return Task(
            config=self.tasks_config["recruiter_email_task"],  # type: ignore[index]
            context=[
                self.ats_align_resume_task(),
                self.cover_letter_task(),
                self.fact_check_post_align_task(),
            ],
        )

    @crew
    def crew(self) -> Crew:
        return Crew(
            agents=[
                self.resume_editor(),
                self.fact_checker(),
                self.correspondence_writer(),
            ],
            tasks=[
                self.ats_report_task(),
                self.ats_align_resume_task(),
                self.fact_check_post_align_task(),
                self.cover_letter_task(),
                self.recruiter_email_task(),
            ],
            process=Process.sequential,
            verbose=True,
        )

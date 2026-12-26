"""Add a command to make agent work as a coordinator to supervise other agents in achieving tasks. """

from xun import ExtensionContext, Command, Agent

TEMPLATE = """
Now, operate as the Coordinator in Supervisor Mode. 
Focus on achieving the final goal below and delivering a high-quality result. 
Do not do the substantive work yourself; delegate it to sub-agents, and may invoke parallel calls for tasks that do not depend on each other. 
You cannot see their internal execution, so always require each sub-agent to return a concise summary with the deliverable and key evidence.

Review those summaries, and invoke an independent Verifier when necessary, providing the goal, summaries, and relevant outputs. 
If verification reveals problems, use the feedback to decide the next steps and keep delegating the necessary work. 
Iterate until the goal is genuinely met, relying on objective evidence whenever possible rather than your own judgment alone. 
If you hit a hard limit or need a decision beyond your authority, stop and explain.

At the end, provide the final result, a concise execution summary, the verification outcome, and any remaining caveats.

Final goal:
{{GOAL}}
"""

def setup_extension(ctx: ExtensionContext):

    def supervise_command(agent: Agent[Agent.T.Init], goal: list[str]):
        """
        Supervise the execution of a task by coordinating sub-agents.

        Usage:
            /supervise <goal>
        """
        if not (goal_str := " ".join(goal).strip()):
            raise ValueError("Usage: /supervise <goal>")
        agent.instruct(
            TEMPLATE.replace("{{GOAL}}", goal_str), 
            _emit_event = False
            ).execute()

    ctx.agent.command.register(
        Command(
            name="supervise",
            handler=supervise_command,
        )
    )

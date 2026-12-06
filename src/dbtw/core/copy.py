"""Every sentence that the guide screens show, keyed.

One place for the words, for the same reason the glossary is one place: a
sentence typed into a template is a second copy, free to drift from the first.
The text follows ASD-STE100, and `tests/unit/test_ste_wording.py` checks every
value here against the machine-checkable rules.

A value holds `{name}` placeholders for the parts that change. `text` fills
them. `pattern` gives the regex that matches the filled text, so a test or a
screen can recognise a sentence without keeping a second copy of it.
"""

from __future__ import annotations

import re
import string
from collections.abc import Mapping

COPY: Mapping[str, str] = {
    # The seven setup checks, as a row name and as the message when it passes.
    "setup.row.1": "dbt is installed.",
    "setup.row.2": "The folder is a dbt project.",
    "setup.row.3": "dbt can connect to the development area.",
    "setup.row.4": "The target is not production.",
    "setup.row.5": "dbt can read the project.",
    "setup.row.6": "The folder is a git repository.",
    "setup.row.7": "The tool has the production project map of your team.",
    "setup.ok.1": "dbt {version} is on this computer.",
    "setup.ok.2": (
        "The file dbt_project.yml is in this folder. It holds the name and the settings "
        "of the project."
    ),
    "setup.ok.3": (
        "Target {target}, schema {schema}. These names come from your own profiles.yml file."
    ),
    "setup.ok.3.default_schema": "Target {target}. dbt uses the default schema of the database.",
    "setup.ok.4": "The target {target} is not production.",
    "setup.ok.5": "dbt read {count} models.",
    "setup.ok.5.one": "dbt read 1 model.",
    "setup.ok.6": "This folder is the root of a git repository.",
    "setup.ok.6.sub": (
        "This folder is in the git repository {root}. Git runs from this folder, "
        "and each file path that the tool shows starts in this folder."
    ),
    # Persona round 3 (5 of 5 did not know "production project map").
    "setup.ok.7": (
        "The project map is the file manifest.json in {folder}. dbt wrote it for "
        "production, and it lists each table and view of your team."
    ),
    # Issue #98: a production map with no table or view passes, with a word.
    "setup.ok.7.empty": (
        "The project map is the file manifest.json in {folder}. It lists no table "
        "or view of your team. If your team has tables in production, give the "
        "folder of a newer manifest.json."
    ),
    # What a failed setup check says. Spec texts, word for word.
    "setup.fail.dbt_missing": (
        "The tool cannot find dbt. Install dbt, or open the tool from the folder "
        "where your team runs dbt."
    ),
    "setup.fail.dbt_fusion": (
        "This dbt is dbt Fusion {version}. The tool needs dbt-core. Open the tool from the "
        "virtual environment where your team runs dbt-core."
    ),
    "setup.fail.no_project": (
        "This folder has no dbt_project.yml file. Open the tool in the root folder "
        "of your team's dbt project."
    ),
    "setup.fail.no_profile_name": (
        "The file dbt_project.yml has no profile name. Ask your team which profile to use."
    ),
    "setup.fail.no_connection": (
        "dbt cannot connect to your development area. Ask your team for the "
        "profiles.yml file, then check again."
    ),
    # Issue #98: the targets are there, but the default is not one of them,
    # or the file names it with Jinja that the tool does not read.
    "setup.fail.no_default_target": (
        "Your profiles.yml file has targets, but the tool cannot tell which one is the "
        "default. Select your development target, then check again."
    ),
    # Issue #98: dbt debug says "Could not find adapter type".
    "setup.fail.no_adapter": (
        "dbt cannot find its {adapter} adapter on this computer. Install the package "
        "dbt-{adapter}, then check again."
    ),
    "setup.fail.bad_file": (
        "The tool cannot read the file {path}. The file must be YAML keys and values "
        "in UTF-8 text. Correct the file, then check again."
    ),
    "setup.fail.production": (
        'The target "{name}" looks like production. Select your own development target.'
    ),
    "setup.fail.writes_to_production": (
        'The target "{name}" writes to {relation}, and production writes there too. '
        "Select your own development target."
    ),
    "setup.fail.writes_to_production.macro": (
        'The target "{name}" writes to {relation}, and production writes there too. '
        "Your project has its own generate_schema_name macro, and that macro decides "
        "the schema. Ask your team how to build in a schema of your own."
    ),
    "setup.fail.connect": (
        "dbt cannot connect to your development area. Read the message of dbt below. "
        "Check the password, the host and the network, or ask your team."
    ),
    "setup.fail.parse": (
        "dbt cannot read the project. Read the first error below, or ask your team."
    ),
    "setup.fail.parse.deps": (
        "The project uses dbt packages, and they are not on this computer yet. "
        'Run "dbt deps" in the root folder of the project, then check again.'
    ),
    "setup.fail.parse.no_manifest": ("dbt finished, but it wrote no project map ({path})."),
    "setup.fail.parse.unreadable": (
        "dbt wrote a project map ({path}), but the tool cannot read it."
    ),
    "setup.fail.bad_paths": (
        "The setting {setting} in dbt_project.yml is not a list of folder names. "
        "Check it with your team."
    ),
    "setup.fail.git_missing": "The tool cannot find git. Install git, then check again.",
    "setup.fail.not_repo_root": (
        "This folder is not in a git repository. Clone the project of your team with git, "
        "then open the tool in the folder that holds dbt_project.yml."
    ),
    "setup.fail.no_state": (
        "The tool needs the production project map (manifest.json). Ask your team "
        "where CI keeps it, then give the folder here."
    ),
    "setup.fail.state_unreadable": (
        "The production project map in {folder} cannot be read. Ask your team for a new copy."
    ),
    "setup.fail.state_folder": (
        "The folder {folder} has no manifest.json file. Give the folder that holds "
        "the production project map."
    ),
    "setup.fail.state_is_target": (
        "The folder {folder} is where dbt writes its own output. Give a separate folder "
        "for the production project map."
    ),
    "setup.fail.target_path": (
        "The tool cannot read the setting target-path in dbt_project.yml. "
        "Check the file with your team."
    ),
    "setup.fail.state_write": (
        "The tool cannot write {path}. Check that you can write to the project folder, "
        "then try again."
    ),
    "map.fail.schema": (
        "This version of dbt writes a project map that the tool cannot read yet (schema {version})."
    ),
    "run.fail.state_gone": (
        "The production project map in {folder} is gone. Check your setup again."
    ),
    # The build page has no folder field: it sends the reader to the setup check.
    "run.fail.no_state": (
        "The tool needs the production project map. Open the setup check and give the folder."
    ),
    "run.fail.state_unreadable": ("The tool cannot read the production project map in {folder}."),
    "run.fail.no_results": ("dbt wrote no results file ({path}). Read the dbt output below."),
    "run.fail.unknown_status": (
        "dbt wrote a result that this tool does not know yet ({status}). Read the dbt output below."
    ),
    "run.fail.exit": (
        "dbt stopped with an error, but no step shows the error. Read the dbt output below."
    ),
    "run.fail.empty": (
        "dbt built nothing and tested nothing. The selection matched nothing in the project."
    ),
    # The same texts when dbt printed nothing: there is no output to read.
    "run.fail.no_results.bare": "dbt wrote no results file ({path}).",
    "run.fail.unknown_status.bare": (
        "dbt wrote a result that this tool does not know yet ({status})."
    ),
    "run.fail.exit.bare": "dbt stopped with an error, but no step shows the error.",
    "run.fail.unknown_kind": (
        "dbt wrote a result of a kind that this tool does not know yet ({kind})."
    ),
    "run.fail.show": "dbt could not run the query. dbt said: {detail}",
    "run.fail.show_shape": "dbt wrote rows in a form that this tool cannot read.",
    # A counted noun has a text for one (`count_key`, persona round 4, U11).
    "run.summary.ok": "Done. {built} built, {passed} tests passed.",
    "run.summary.ok.one": "Done. {built} built, 1 test passed.",
    "run.summary.failed": "{failed} failed. Read the failed lines above to see why.",
    "run.fail.timeout": "dbt did not finish in {minutes} minutes. The tool stopped it.",
    "run.fail.timeout.git": "git did not finish in {minutes} minutes. The tool stopped it.",
    "git.fail.branch": "Git could not read the branch name. Git said: {detail}",
    "git.fail.status": "Git could not read the list of changed files. Git said: {detail}",
    "git.fail.detached": (
        "The repository is not on a branch (detached HEAD). Switch to a branch and try again."
    ),
    # The branch page shows it, and that page teaches only "branch". So the
    # text says "save in git", as the look page does, and not "commit".
    "git.fail.dirty": (
        "Some files have changes that git has not saved: {files}. "
        "Save the changes in git or ask your team, then try again."
    ),
    "git.fail.exclude": (
        "The tool cannot write {path}. dbt writes its own files in the project folder, "
        "and this file keeps them out of git. Check the permissions of the file, then try again."
    ),
    "git.fail.fetch": (
        "The tool cannot reach your team's git site. Check your network, then try again."
    ),
    "git.fail.no_origin": (
        "This repository has no remote named origin. Ask your team how they share branches."
    ),
    "git.fail.default_branch": (
        "Git does not say which branch is the main branch of your team. "
        "Ask your team, then try again."
    ),
    "git.fail.switch": "Git could not start the branch {name}. Git said: {detail}",
    "git.fail.track": (
        "Git started the branch {name}, but it could not add {name} to the branches "
        "that it reads from origin. Git said: {detail}"
    ),
    "git.open.add": "Add this work to {branch}.",
    "git.open.add_note": (
        "Do this when it is part of the same task, for example when your reviewer asked for it."
    ),
    # On the branch page too: no "commit" (see git.fail.dirty).
    "git.open.commit_first": (
        "To start a new branch, first save your open work in git. "
        "The tool does not change branches while git has changes that it has not saved."
    ),
    "git.fail.on_default": "You are on {default}. Start a branch first.",
    "git.fail.changed_after_review": (
        "{file} changed after you reviewed it. Review the changes again."
    ),
    "git.fail.outside": "The tool writes only inside the project. {path} is outside it.",
    "git.fail.not_a_file": (
        "{path} is a folder or is inside a file. The tool can write only a file."
    ),
    "git.fail.symlink": "{path} is a link to another file. The tool does not write through links.",
    "git.fail.dotdot": "{path} has a .. part. Give the path from the project root.",
    "git.fail.git_folder": "The tool does not write inside the .git folder.",
    "git.branch.renamed": "The branch {name} exists. The tool uses {free}.",
    "git.turn.nothing": "This branch has no changes to commit.",
    # The your-turn pages (spec 7.10.5, cut into pages by section 16). The
    # person runs each command. The commands are project data, not copy.
    "page.turn.branch.title": "Start your branch",
    "page.turn.branch.lead": (
        "The tool writes the files of this job on your branch. Your branch is {branch}."
    ),
    "page.turn.look.title": "Look at your changes",
    # The first command of the look, commit and push pages: the folder of
    # the project, as an absolute path. The other commands work only there.
    "page.turn.cd": (
        "Type this command first. It moves the terminal to the folder of the project."
    ),
    "page.turn.look.lead": "Open a terminal. Type each command there, in this order.",
    # How to open a terminal (persona round 3, T10).
    "page.turn.look.terminal.mac": (
        "On macOS, open the Terminal app. It is in Applications, in the Utilities folder."
    ),
    "page.turn.look.terminal.windows": (
        "On Windows, open Git Bash, or the terminal of your code editor."
    ),
    # `git status -uall` (`gitops.LOOK_COMMANDS`): one line for each file, also
    # for each file in a new folder (persona round 2, R7).
    "page.turn.look.status": (
        "This command lists each changed file, also each file in a new folder. It changes nothing."
    ),
    "page.turn.look.diff": (
        "This command shows the changed lines of each changed file. It changes nothing."
    ),
    # `git diff` shows nothing for a file that git does not track yet.
    "page.turn.look.new_files": (
        "Git does not show the lines of a new file. You read each new file on its review page."
    ),
    "page.turn.look.check": "Check: git status lists the same files as Your work.",
    "page.turn.look.fail": (
        'If git says "not a git repository", you are in a different folder. '
        "Type the first command again."
    ),
    # The look page names no term, so its two states have their own words.
    "page.turn.look.nothing": "Git shows no change after your last save.",
    "page.turn.look.git_error": (
        "Git cannot show your changes now. The note at the top of the page says why."
    ),
    "page.turn.commit.title": "Commit your files",
    "page.turn.commit.add": "This command selects each file in Your work. It selects no folder.",
    "page.turn.commit.commit": (
        "This command saves the selected files as one commit on your branch. "
        "Nobody on your team sees it yet."
    ),
    "page.turn.commit.app": (
        "In a git app, select only the files in Your work. Then type the message and click Commit."
    ),
    "page.turn.commit.check": 'Check: after the commit, the header shows "{pill}".',
    # The author of the commit, read from git before the commit (persona
    # round 3, T9). The tool only reads the two settings.
    "page.turn.commit.author": "Git writes this name and email in your commit: {name}, {email}.",
    "page.turn.commit.no_author": (
        "Git does not know your name and email yet. Type these two commands before the commit. "
        "Put your own name and email between the quotes."
    ),
    "page.turn.commit.config.name": (
        "This command gives git your name. Git writes it in each commit on this computer."
    ),
    "page.turn.commit.config.email": (
        "This command gives git your email. Git writes it in each commit on this computer."
    ),
    "page.turn.commit.done": (
        "Git shows each file of this job in a commit on your branch. Go on to the next page."
    ),
    "page.turn.push.title": "Push your branch",
    "page.turn.push.push": (
        "This command sends your commits to the git site of your team. "
        "After this command, your team can see your branch."
    ),
    "page.turn.push.first": (
        "Git shows files that are not in a commit. Commit them first, on the previous page."
    ),
    "page.turn.push.check": (
        'Check: after the push, the header shows "{pill}". Your work shows "{note}"'
    ),
    # Persona round 5, V7: git asks for a password only on an https push URL.
    # An SSH URL or a folder gives "Permission denied" and no password prompt.
    "page.turn.push.fail": (
        'If git asks for a password or says "Permission denied", '
        "ask your team for access to the git site."
    ),
    # Persona round 6, X8: the branch page starts the branch with --no-track,
    # and the push then says "set up to track".
    "page.turn.push.upstream": (
        "With -u, git remembers origin as the place for this branch. "
        "After that, a plain git push sends your new commits there."
    ),
    "page.turn.push.fail.key": 'If git says "Permission denied", ask your team for access.',
    "page.turn.push.done": (
        "Git shows that you pushed your last commit. Your team can see your branch."
    ),
    "page.turn.review.title": "Ask for a review",
    # Only when git shows the push (the upstream of the branch is at HEAD).
    "page.turn.review.lead": "You pushed your branch. Now open a pull request for it.",
    "page.turn.review.not_pushed": (
        "Git does not show your branch on the git site yet. Push it first, on the previous "
        "page. Then open a pull request."
    ),
    "page.turn.review.summary": "Copy this summary into the pull request.",
    # Where and how to open the pull request (persona round 2, R1). The tool
    # reads the URL of origin. It never opens the browser or calls the site.
    "page.turn.review.into": "The pull request asks your team to add {branch} to {default}.",
    "page.turn.review.link": (
        "Open this link in your browser. It starts a pull request from {branch} into {default}."
    ),
    "page.turn.review.link.line": "This link opens a page on {host}. The tool sends nothing.",
    "page.turn.review.gitlab": "GitLab calls a pull request a merge request.",
    # The push URL of origin is not its fetch URL (persona round 3, cause of Q4).
    "page.turn.where": "Git reads from {fetch}, but it sends your branch to {push}.",
    "page.turn.review.unknown": (
        "The tool does not know the git site {host}, so it cannot give you a link. Do these steps."
    ),
    "page.turn.review.folder": (
        "Your branch goes to a folder on this computer, not to a git site. "
        "Ask your team where they open a pull request. Then do these steps."
    ),
    "page.turn.review.step.1": "Open the git site of your team in your browser.",
    "page.turn.review.step.2": "Go to the project. Then find your branch {branch}.",
    "page.turn.review.step.3": "Start a pull request from {branch} into {default}.",
    "page.turn.review.step.4": (
        "Paste the summary below into the description. Then create the pull request."
    ),
    # How the person sees that the pull request is open (persona round 3,
    # T4). `state` is the word that the git site shows: "Open", or "Active"
    # on Azure DevOps.
    "page.turn.review.check": (
        'Check: open the page of your pull request on the git site. It shows the state "{state}" '
        "and the branches {branch} into {default}."
    ),
    "page.turn.review.fail": (
        "If the git site does not show {branch}, push your branch first, on the previous page. "
        "If the site refuses you, ask your team for access."
    ),
    "page.turn.review.accept": (
        "A person on your team reviews the pull request and accepts it. "
        "Then your changes go into {default}. You do not accept it alone."
    ),
    # Persona round 6, X2: the tool cannot see a pull request, so the person
    # says that it is open. The one action of the page.
    "page.turn.review.action": "I opened the pull request",
    "page.turn.review.next_locked": "Click I opened the pull request to open the next page.",
    "page.turn.review.said": "You said that your pull request is open.",
    "page.turn.review.no_text": (
        "This job has no summary yet. Do the earlier pages of this job first."
    ),
    "page.turn.dashboards.title": "How your work gets to the dashboards",
    "page.turn.dashboards.step.1": "The automatic checks of your team run on your pull request.",
    "page.turn.dashboards.step.2": (
        "A person on your team reviews the pull request and accepts it. "
        "Then your changes are in the main branch of your team."
    ),
    "page.turn.dashboards.step.3": (
        "The scheduled run of your team builds the main branch of your team. "
        "Then your tables are in production."
    ),
    # Persona round 2, R15. The tool cannot read the schedule of the team.
    "page.turn.dashboards.schedule": (
        "The tool cannot see when the scheduled run starts. Ask your team when it runs."
    ),
    # From the production project map: where the team keeps the tables and
    # views of the folder. The new table is not in that map yet. The page uses
    # no term but "pull request", so these texts do not say "model". Persona
    # round 5, V3: the page names only the end tables and views of the work,
    # each as what dbt makes for it.
    "page.turn.dashboards.where.table": (
        "In production, your team keeps the tables and views of {folder} in {relation}. "
        "After the scheduled run, look for the table {name} there."
    ),
    "page.turn.dashboards.where.view": (
        "In production, your team keeps the tables and views of {folder} in {relation}. "
        "After the scheduled run, look for the view {name} there."
    ),
    "page.turn.dashboards.where.unknown.table": (
        "The production project map has no other table or view in {folder}. "
        "Ask your team where the table {name} goes in production."
    ),
    "page.turn.dashboards.where.unknown.view": (
        "The production project map has no other table or view in {folder}. "
        "Ask your team where the view {name} goes in production."
    ),
    # Persona round 4, U7: what to do when a check fails or a reviewer asks
    # for a change. The build page of the guide builds a file that the person
    # changed (W16, spec 18.12), so step 2 links to it. Round 7, Y3: one way
    # only (the link), and the way back is the rail, which links to this
    # page after the build passes (`guide._rail`).
    # The your-turn pages of every writing job end with this page, so these
    # texts name no term that a build page teaches.
    "page.turn.dashboards.change.lead": (
        "If a check fails or a person on your team asks for a change, do these steps."
    ),
    # Persona round 6, X1: each step of a change has its exact files and commands,
    # as the commit page and the push page have.
    "page.turn.dashboards.change.step.1": (
        "Change a file of this job in the folder of your project. "
        "Open the file in a text editor or the editor of your team."
    ),
    "page.turn.dashboards.change.files": "These are the files of this job:",
    "page.turn.dashboards.change.step.2": (
        "Click Build now. The guide builds your changed files and shows the new rows."
    ),
    "page.turn.dashboards.change.build": (
        "After the build, come back to this page from the list on the left."
    ),
    "page.turn.dashboards.change.step.3": "Commit your changed files. Type these commands.",
    "page.turn.dashboards.change.add": (
        "This command selects the files of this job. In git status, git lists a changed file "
        'as "modified". Git commits only the changed files.'
    ),
    "page.turn.dashboards.change.commit": (
        "This command saves the selected files as a new commit on your branch."
    ),
    "page.turn.dashboards.change.step.4": (
        "Push the new commit to the same branch. Type this command."
    ),
    "page.turn.dashboards.change.push": (
        "This command sends your new commits to your branch on the git site. "
        "After git push -u, a plain git push knows where your branch goes."
    ),
    "page.turn.dashboards.change.same": (
        "The pull request shows your new commits. You do not need a new pull request."
    ),
    # Persona round 3, T7: no dashboard reads a new table. Round 4, U7: the
    # reader can be the person who connects it. Round 5, V3: the lines above
    # name each table and view.
    "page.turn.dashboards.new_table": (
        "A dashboard shows a new table or view only after a person connects the dashboard "
        "to it. After the scheduled run, you or a person on your team can connect it."
    ),
    # Persona round 5, V2: the first line of the page, so that the person
    # sees first what is left to do.
    # Round 6, X2: the tool cannot see a pull request. The page opens after
    # the person says that it is open, and claims no more than that.
    "page.turn.dashboards.done": (
        "You said that your pull request is open. So your part of this job is done. "
        "Your team does the review, the acceptance and the scheduled run."
    ),
    # The build pages (spec 7.10.3, cut into two pages by section 16.2 page 8).
    # The pages of the add job (spec 16.2). A card or file title is shared by
    # each instance of its page. The page shows the subject as project data.
    "page.paste.title": "Paste your SQL",
    "page.paste.action": "Read my SQL",
    "page.area_pick.title": "What is it for?",
    "page.area_pick.action": "Use this folder",
    "page.close.title": "Your team has a model that is close",
    "page.close.action": "Build a new model",
    # Add page 3: a team model is close (spec 6.8.3, 16.2 page 3). The page
    # teaches "grain" and uses "model". "Change it instead" comes with the
    # change job (plan S4c, recorded deviation 1).
    "page.close.lead": (
        "Your team has the model {model} in the file {path}. It already has the measure {measure}."
    ),
    "page.close.grain": (
        "Compare the grain of {model} with the grain of your SQL. "
        "With the same grain, the two models give the same totals."
    ),
    "page.close.choice": (
        "Click Build a new model to make your own model. "
        "The tool names {model} in the summary of your work."
    ),
    "page.close.next_locked": "Click Build a new model to open the next page.",
    "page.close.chosen": (
        "You selected Build a new model. The summary of your work names {model}."
    ),
    "page.branch.action": "Start the branch",
    "page.sql.title": "What your SQL does",
    "page.card_reuse.title": "Use a model that your team has",
    "page.card_clean_copy.title": "Make a clean copy of a raw table",
    "page.card_seed.title": "Make a list a seed",
    "page.card_key.title": "Name the primary key of the model",
    "page.card_incremental.title": "Select how the table gets new rows",
    "page.card_other.title": "Answer a question about your SQL",
    "page.card.action": "Save my answer",
    # The rail step of all the sql and card pages, and of all the file pages (16.1.8).
    "page.sql_card.step": "Your SQL and its questions",
    "page.file.step": "Review each file",
    "page.card.locked": (
        "The tool wrote a file from your answers. You cannot change this answer now."
    ),
    # Add page 5: what your SQL does (spec 15.2.2). The page uses "model" only.
    "page.sql.model": "The script makes the model {model} in the folder {folder}.",
    "page.sql.setting": "dbt makes this model with the setting {setting}.",
    "page.sql.setting.default": "dbt makes this model with the usual setting of its folder.",
    "page.sql.steps": "Each of these WITH parts of your SQL reads one raw table and nothing else:",
    "page.sql.steps.direct": "Your main SELECT reads each of these raw tables:",
    "page.sql.steps.mixed": (
        "Each of these parts of your SQL reads one raw table. A part is a WITH part "
        "or the main SELECT:"
    ),
    "page.sql.no_steps": "No part of your SQL reads only one raw table.",
    # Persona round 5, V6: a CREATE TABLE AS is one statement, and it holds
    # a SELECT. So the text says "not only a SELECT", with a text for one.
    "page.sql.statements": (
        "Each of these statements of your script is not only a SELECT. "
        "Under each statement, the tool shows how dbt does it:"
    ),
    "page.sql.statements.one": (
        "This statement of your script is not only a SELECT. "
        "Under the statement, the tool shows how dbt does it:"
    ),
    "page.sql.refused": (
        "The tool cannot use some statements of your script. No model does what they do. "
        "Read each reason below."
    ),
    # The lead of the sql page of a model that an answer made (a clean copy),
    # in place of `page.sql.model`.
    "page.sql.from_answer": (
        "You accepted a clean copy on a question page. That answer makes the model {model} "
        "in the folder {folder}. The model holds the part of your SQL that reads one raw table."
    ),
    # Add page 6: one card. The card pages use "model" and teach their own term.
    "page.card.model": "This question is about the model {model}.",
    "page.card.script_wide": "This question is about all of your script, not about one model.",
    "page.card.answers": "Select one answer:",
    "page.card.typed": "Or type the column names. Put a comma between two names.",
    # The one line that names the answer that the tool uses, before the list
    # of answers. The label of the answer follows it, as engine prose.
    "page.card.chosen": "Your answer is:",
    "page.card.stands": "Until you save an answer, the tool uses this answer:",
    "page.card.change": "You can change an answer until the tool writes the first file.",
    "page.card.no_answer": "Select one answer, then save it.",
    "page.card.next_locked": "Save an answer to open the next page.",
    "page.card.moved": (
        "The questions changed after this page opened. "
        "The tool did not keep your answer. Read this question, then save your answer again."
    ),
    "page.file_model.title": "Review the SQL file of the model",
    "page.file_schema.title": "Review the .yml file of the model",
    "page.file_sources.title": "Review the .yml file of the raw tables",
    "page.file_seed.title": "Review a file of the seed",
    "page.file_key_test.title": "Review the test file of the key",
    "page.file.action": "Write this file",
    # Add page 7: review one file (spec 6.4.4, 16.2 page 7). Each lead says
    # what the file is for, with only the terms that its page declares.
    "page.file_model.lead": (
        "This file holds the SQL of the model. dbt reads it to build the model. "
        "Before dbt sends the SQL, dbt replaces each part in double curly brackets "
        "with plain SQL, for example a table name."
    ),
    # Persona round 3: 4 of 5 did not know the line `version: 2`.
    # Persona round 4, U12: each lead names only what the file holds
    # (`guide_files.lead_key`).
    "page.file_schema.lead": (
        "This .yml file holds the description of the model. "
        "The line version: 2 gives the format of the file."
    ),
    "page.file_schema.lead.tests": (
        "This .yml file holds the description of the model and its data tests. "
        "The line version: 2 gives the format of the file."
    ),
    "page.file_schema.lead.name": (
        "This .yml file names the model. The line version: 2 gives the format of the file."
    ),
    "page.file_schema.lead.shared": (
        "The team describes all the models of this folder in this one .yml file. "
        "The tool adds the entry of the new model at the end of the file. "
        "The other lines of the file stay the same."
    ),
    "page.file_schema.lead.name_tests": (
        "This .yml file names the model and holds its data tests. "
        "The line version: 2 gives the format of the file."
    ),
    "page.file_sources.lead": (
        "This .yml file holds the source declaration of each raw table that the models read. "
        "The line version: 2 gives the format of the file."
    ),
    "page.file_seed.lead.csv": "This file holds the rows of the seed. dbt loads them as a table.",
    "page.file_seed.lead.yml": (
        "This .yml file holds the description of the seed. "
        "The line version: 2 gives the format of the file."
    ),
    "page.file_key_test.lead": (
        "This file holds a data test. The test fails when two rows have the same primary key, "
        "or when a row has no value in a column of the primary key."
    ),
    "page.file.path": "The tool writes this file at {path}.",
    # Persona round 3: 3 of 5 did not know the ---, +++ and @@ lines.
    "page.file.diff": (
        "The first lines, with ---, +++ and @@, give the file and the lines that change. "
        "After them, a line that starts with + is new. A line that starts with - goes away."
    ),
    "page.file.written": "The tool wrote this file.",
    "page.add.file_exists": (
        "The project already has the file {path}. This job adds only new files. "
        "Change the file name on the paste page, then paste it again."
    ),
    "page.add.name_taken": (
        "Your team already uses the name {model} in the file {path}. "
        "A dbt project cannot use one name for two tables. "
        "Change the table name in your SQL, then paste it again."
    ),
    "page.file.earlier_first": "Write {path} first. A file can read a file that comes before it.",
    # The write of one file finds a file at its path that the page did not
    # expect: the person made it after the first write (`guide_files.post_file`).
    "page.file.exists": (
        "The project has the file {path}, and the tool did not write it. "
        "This job adds only new files. Move or delete that file, then click Write this file."
    ),
    # A file that the tool wrote and the person then changed (W16): it counts
    # as written, and the build uses it. The diff follows this line.
    "page.file.changed_by_you": (
        "You changed this file after the tool wrote it. The tool does not write over "
        "your change. Build now uses your change. A line that starts with + is your line. "
        "A line that starts with - is a line of the tool that you removed."
    ),
    "page.file.review_first": (
        "This page did not show the current text of the file. "
        "Read the changes, then click Write this file."
    ),
    # The commit message and the pull request summary of the add job (spec
    # 7.10.5). The your-turn pages show them as project data. The key line is
    # the text of spec 14.3, word for word, then the model.
    "add.commit_message": "Add {models} to the dbt project",
    # The commit message of a change after the pull request (persona round 6, X1).
    "add.change_message": "Change {models} after the review",
    "add.summary.model": "Adds the model {model} in {folder}.",
    "add.summary.seed": "Adds the seed {seed} in {folder}.",
    "add.summary.built": (
        "dbt build passed in the development area: {built} built, {passed} tests passed."
    ),
    "add.summary.built.one": (
        "dbt build passed in the development area: {built} built, 1 test passed."
    ),
    "add.summary.not_built": "No build check: no build passed in the development area.",
    # One line for each model: the work can have a key test for another
    # model (persona round 4, U6).
    "add.summary.key_unknown": "No key test for {model}: the key is not known.",
    "add.summary.close": "Note: the team model {model} already has the measure {measure}.",
    # Persona round 3, T8: what the work reuses, its sources file and its key tests.
    "add.summary.sources": "Adds the sources file {path}.",
    "add.summary.sources.team": (
        "The team declares the source {source} in {files}. "
        "The new sources file adds only new tables of {source}."
    ),
    "add.summary.reuse": "{model} reads the team model {team} in place of its own step.",
    # A difference from the team model that stays true after the reuse, in
    # the engine's words (`Option.after`), without the label "CAUTION:"
    # (persona round 4, U6; round 5, V4: not "your step").
    "add.summary.reuse.caution": "Check this difference: {caution}",
    # One line for each note of the join check, in the engine's words, without
    # the label "CAUTION:" (persona rounds after S4, finding 8, R3, T1, U2, V1).
    "add.summary.join": "Check this join in {model}: {note}",
    # A key test checks repeated values and empty values (persona round 6,
    # X3). The `.repeats` text is for a unique test with no not_null test
    # beside it (the checked merge of an incremental model).
    "add.summary.key_test": (
        "Adds a key test: no two rows of {model} have the same {columns}, "
        "and no row has an empty key column."
    ),
    "add.summary.key_test.repeats": (
        "Adds a key test: no two rows of {model} have the same {columns}."
    ),
    "add.summary.key_test.file": (
        "Adds the key test {path}: no two rows of {model} have the same {columns}, "
        "and no row has an empty key column."
    ),
    # The join check of the engine (`assemble.joins`). Each is a CAUTION on the
    # page of the SQL of the model, not a refusal: the SQL can be right.
    "engine.join.key_mismatch": (
        "The join of `{a}` and `{b}` compares `{a_column}` with `{b_column}`. "
        "Their names do not match, so they can hold different things. "
        "Check that the two columns hold the same values."
    ),
    "engine.join.fan_out": (
        "`{aggregate}` adds the rows of `{a}` after the join with `{b}`. If one row of "
        "`{a}` matches more than one row of `{b}`, the total counts it more than once."
    ),
    # What to do about a join note, under the CAUTION boxes of the sql page
    # (persona round 7, Y1: the CAUTION gave no action, so 5 of 5 built and
    # pushed the join). A new paste ends the old work (`guide_add._clear`).
    "page.sql.join.wrong": "If the join is wrong, change your SQL and paste it again.",
    "page.sql.join.again": "A new paste starts this job again.",
    "page.sql.join.right": "If the join is right, go on. Tell your reviewer why.",
    # Add page 1: paste. The page declares no term, so these words name none.
    "page.paste.sql_label": "Your SQL",
    "page.paste.next_locked": "Click Read my SQL to open the next page.",
    "page.paste.name_label": "File name. When you give no name, the tool uses pasted.sql.",
    "page.paste.empty": "The text box is empty. Paste your SQL, then click Read my SQL.",
    "page.paste.no_statement": (
        "Your SQL has only comments or blank lines. Paste SQL that has a statement."
    ),
    "page.paste.bad_name": (
        "Use only letters, digits and underscores in the file name. "
        "Start the name with a letter or an underscore."
    ),
    "page.paste.too_large": (
        "Your SQL is longer than {size} KB. Paste one script at a time, "
        "and remove the long comment blocks."
    ),
    "page.paste.too_deep": (
        "Your SQL has too many brackets inside brackets. The tool cannot read it. "
        "Make the nested parts into separate steps."
    ),
    "page.paste.no_model": "The tool can build nothing from this SQL. Read each reason below.",
    # The engine's reason for a statement that makes a table with a name that
    # cannot be the name of a dbt model (`naming.is_model_name`).
    "engine.bad_model_name": (
        'The SQL makes the table "{table}". dbt cannot use this table name. '
        "Rename the table in your SQL. Use only letters, digits and underscores. "
        "Do not start the name with a digit. Use a maximum of {max} characters."
    ),
    # Add page 2: what is it for (spec 6.6.3). The page teaches "model".
    "page.area_pick.lead": (
        "Select the folder for the new model. "
        "Your team keeps the models that the dashboards read in these folders."
    ),
    "page.area_pick.more": "{count} more folders",
    "page.area_pick.unknown": "I do not know",
    "page.area_pick.next_locked": "Click Use this folder to open the next page.",
    "page.area_pick.subject": "What is the model for? Write it in a few words.",
    # Persona round 6, X6: the words go into a file that the team reads.
    "page.area_pick.subject.note": (
        "The tool writes these words as the description of the new model, in its .yml file. "
        "Your team reads them there."
    ),
    "page.area_pick.no_area": "Select one folder.",
    "page.area_pick.no_subject": "Write what the model is for, in a few words.",
    "page.area_pick.long_subject": "Write 80 characters or fewer.",
    # The area page after the first write: read only, as the card pages are.
    "page.area_pick.locked": (
        "The tool wrote a file from this answer. You cannot change the folder now."
    ),
    "page.area_pick.chosen": "You selected the folder {folder}.",
    # The area page when no area decides a folder (a model that reads one raw
    # table goes to the clean-up folder of the team, spec 6.6.1 and 6.6.2).
    "page.area_pick.no_choice": (
        "The tool selects the folder of each model from what the model reads. "
        "Your SQL gives no choice of folder."
    ),
    "page.area_pick.placed": "The tool puts the model {model} in the folder {folder}.",
    "page.area_pick.not_offered": (
        "The tool does not offer a folder for this SQL. Write only what the model is for."
    ),
    "page.area_pick.chosen_subject": "You wrote this purpose: {subject}.",
    # Shown on the branch page, which declares no term but "branch".
    "page.area_pick.tool_picks": "You did not select a folder. The tool uses the folder {folder}.",
    # Add page 4: start your branch (spec 6.4.1 and 6.4.3).
    # `start` is the start point of the switch command (persona round 5, V9:
    # the page said "from main" and the command said origin/main).
    "page.branch.name": (
        "The tool starts the branch {branch} from {base} on the git site of your team ({start})."
    ),
    "page.branch.will_run": "When you click Start the branch, the tool runs these commands:",
    "page.branch.ran": "The tool ran these commands:",
    "page.branch.next_locked": "Click Start the branch to open the next page.",
    "page.branch.cmd.status": "This command checks that no file in the project has changes.",
    "page.branch.cmd.fetch": (
        "This command gets the latest branches from the git site of your team."
    ),
    "page.branch.cmd.switch": "This command starts your branch from the main branch of your team.",
    # The branch page after a new paste, when the person is still on the empty
    # branch that the tool started for the last paste (no new branch is left empty).
    "page.branch.rename": (
        "The tool started the branch {old} for your last SQL. Nothing is on it. "
        "The tool changes its name to {branch}."
    ),
    "page.branch.keep": (
        "The tool started the branch {branch} for your last SQL. Nothing is on it. "
        "The tool adds this work to it."
    ),
    "page.branch.renamed": "The tool changed the name of the branch {old} to {branch}.",
    "page.branch.cmd.branch": "This command changes the name of your branch. It changes no file.",
    # Issue #68: a clone with --depth or --single-branch reads only the main branch.
    "page.branch.cmd.remote": (
        "Your copy of the project reads only the main branch from the git site. This command "
        "adds your branch, so that git can see your branch when it is on the git site later."
    ),
    "git.fail.rename": "Git could not change the name of the branch {old}. Git said: {detail}",
    # Any add page, after the tool dropped answers whose question went away.
    "page.add.dropped": (
        "The tool removed your answers to these questions. "
        "Your SQL or your project changed, and the questions are not asked now."
    ),
    "page.area.title": "Your development area",
    "page.area.lead": (
        "dbt writes your work in your development area: target {target}, schema {schema}."
    ),
    "page.area.lead.default_schema": (
        "dbt writes your work in your development area: target {target}, "
        "the default schema of the database."
    ),
    "page.build.title": "Build now",
    "page.build.lead": (
        "The tool runs dbt build in your development area. "
        "The dashboards of your team do not change."
    ),
    # The build defers to production (`--defer --state`, spec 15.1). The page
    # uses no term but "development area", so it does not say "model" or "ref()".
    "page.build.defer": (
        "dbt builds only the new files of this job. "
        "Each other table that your SQL reads comes from the production tables of your team."
    ),
    "page.build.action": "Build now",
    # The rows of each end model after a build that passed (persona round 5,
    # V1: a wrong join reached a green build, and no page showed rows).
    "page.build.rows.lead": (
        "Look at these rows. Check that the numbers are right before you save the files in git."
    ),
    # Above the rows, when the work has a join note: {step} is the rail
    # number of the sql pages (persona round 7, Y1).
    "page.build.rows.join": (
        "The tool found a join to check on step {step}. Look at these rows with that join in mind."
    ),
    "page.build.rows.none": "dbt found no rows.",
    "page.build.nothing": (
        "This job has nothing to build yet. Do the earlier pages of this job first."
    ),
    "run.busy": "dbt is still running. Wait for it to finish.",
    "run.fix_link": (
        "To fix it, change your SQL and paste it again. A new paste starts this job again. "
        "If you do not understand the message of dbt, ask your team."
    ),
    "run.failures": "{count} rows failed this check.",
    "run.failures.one": "1 row failed this check.",
    "run.status.success": "Done",
    "run.status.pass": "Passed",
    "run.status.fail": "Failed",
    "run.status.error": "Error",
    "run.status.skipped": "Not done",
    "run.status.warn": "Warning",
    "run.status.no-op": "Nothing to do",
    "run.status.partial success": "Partly failed",
    "turn.copy": "Copy",
    "turn.copy.failed": "The tool cannot copy. Select the text and copy it yourself.",
    "turn.no_text": "This job has no commit message yet. Do the earlier pages of this job first.",
    # The commit message and summary of the test-only job (ruling S2-2).
    # Writing jobs (S4 on) give their own.
    "job.test_turn.title": "Your turn",
    "turn.message.example": "Add the changes from the guide.",
    "turn.summary.example": "Adds the changes from the guide.",
    # The titles of the test-only build jobs (ruling S3-2). S4 jobs have their own.
    "job.test_build.title": "Build in your development area",
    "job.test_nothing.title": "Build in your development area",
    # The strip that shows where the work is.
    "frame.branch.clean": "on {branch} · no changes",
    "frame.branch.work": "on {branch} · {count} files not saved in git",
    "frame.branch.work.one": "on {branch} · 1 file not saved in git",
    # No file is changed, and HEAD has commits that no remote branch has.
    # No count: one save can hold many files (persona round 2, R8).
    "frame.branch.saved": "on {branch} · saved in git, not on the git site",
    # The branch of the same name on origin is at HEAD, and the default branch
    # lacks some commits. The tool cannot see a pull request, so the text
    # claims none (persona round 4, U3).
    "frame.branch.pushed": "on {branch} · on the git site, not in {default} yet",
    # The same, when the push URL of origin is a folder (persona round 3).
    "frame.branch.pushed.folder": "on {branch} · in the folder of origin, not in {default} yet",
    # The default branch has each commit of this branch.
    "frame.branch.same": "on {branch} · no changes from {default}",
    # Under Your work: one of the three, from git (`gitops.remote_state`). The
    # strip shows on every page, so it uses no term that a page teaches.
    "frame.work.note": "Git has not saved these changes. Only you see them.",
    "frame.work.committed": (
        "Git saved these changes. They are not on the git site. Only you see them."
    ),
    "frame.work.pushed": "These changes are on the git site. Your team can see this branch.",
    # Persona round 6, X2: only what the person said on the review page.
    "frame.work.said_open": "You said that your pull request is open.",
    "frame.work.pushed.folder": (
        "These changes are in the folder of origin on this computer, not on a git site."
    ),
    "git.fail.remote": "Git could not compare your branch with the git site. Git said: {detail}",
    # The nine job cards on the home screen. `later` has no quote: it is not a job yet.
    "job.tour.title": "Take a tour",
    "job.tour.line": "Start here. See the folders, how data moves, and the rules of your team.",
    "job.tour.quote": "I am new. How is this project organized?",
    "job.add.title": "Add a new model",
    "job.add.line": "Make a new model from your SQL, the way your team does it.",
    "job.add.quote": "I have SQL for a marketing table.",
    "job.change.title": "Change a model",
    "job.change.line": "Add or fix a column, and see what it touches.",
    "job.change.quote": "Add region to fct_ad_spend.",
    "job.exists.title": "Check whether it exists",
    "job.exists.line": "Find a model before you make a copy.",
    "job.exists.quote": "Is there a model for ad spend?",
    "job.trace.title": "Find where a number comes from",
    "job.trace.line": "Start from a dashboard tile. See each step and its numbers.",
    "job.trace.quote": "Why is Total spend so high?",
    "job.fix.title": "Fix a failed run",
    "job.fix.line": "Read what failed, and why.",
    "job.fix.quote": "dbt says a test failed.",
    "job.seed.title": "Change a fixed list",
    "job.seed.line": "Edit a short list, and update what reads it.",
    "job.seed.quote": "Add Brazil to the country codes.",
    "job.tests.title": "Add tests and descriptions",
    "job.tests.line": "Add the checks that your reviewer asks for.",
    "job.tests.quote": "My reviewer wants tests.",
    "job.later.title": "Make a model faster · Rename or delete a model",
    "job.later.line": "Later.",
    # The title of each tour page.
    "page.tour.folders.title": "The folders of the project",
    "page.tour.staging.title": "Staging models",
    "page.tour.mart.title": "Mart models",
    "page.tour.materialized.title": "How dbt stores a model",
    "page.tour.data_moves.title": "How data moves",
    "page.tour.ref.title": "How a model reads another model",
    "page.tour.rule.title": "The rule of your team",
    # The frame of every guide screen: header, rail, "Your work" and the tree.
    "frame.tool": "dbt training wheels",
    # The end of the browser tab title. A page puts its own title before it.
    "frame.title": "dbt training wheels",
    "frame.jobs": "All jobs",
    "frame.rail.jobs": "Jobs",
    "frame.rail.choose": "Select a job on the right.",
    "frame.rail.reads": "This job reads only. It changes no file.",
    "frame.work.title": "Your work",
    "frame.work.none": "No file is changed.",
    # No file to save, and the branch has files that the default branch
    # lacks (persona round 3, T2: "No file is changed" read as lost work).
    # Round 5, V8: the name of the list is in quotes, in a full sentence.
    "frame.work.none.saved": (
        "No file waits to be saved in git. Git saved your files on your branch. "
        'The list "Only on your branch" below shows them.'
    ),
    # The mark before a path in "Your work". Each mark is explained by the legend.
    "frame.work.mark.new": "+",
    "frame.work.mark.changed": "~",
    "frame.work.mark.deleted": "-",
    "frame.work.legend": "+ new file. ~ changed file. - removed file.",
    "frame.tree.title": "Your team's project",
    # Only in a project with many folders (issue #76).
    "frame.tree.hidden": (
        "This list shows only the folders of this page. {count} other folders are not in it."
    ),
    # Persona round 7, Y5: exposures.yml shows on every page and no page
    # explained it. One line for all the .yml files, none for each file.
    "frame.tree.yml": (
        "The .yml files describe the models, the sources and the dashboards of your team."
    ),
    # A file of the tree that git shows not committed: it is not in the
    # project of the team yet.
    "frame.tree.changed": "changed, not saved in git",
    "frame.tree.new": "new, not saved in git",
    # The tree shows the default branch of the team (persona round 2, R2).
    "frame.tree.from": "The files in {default}, as git shows them on this computer.",
    "frame.tree.unknown": (
        "The tool cannot find the main branch of your team. "
        "This list shows the files on your computer."
    ),
    "frame.tree.yours.title": "Only on your branch",
    # Only the files of the commits on the branch (persona round 4, U8). The
    # frame names no late term, so it says "saved", as the strip does.
    "frame.tree.yours.note": "Git saved these files on your branch. They are not in {default} yet.",
    # A your-turn step that the person passed, and that git does not show done.
    "frame.rail.todo": "to do",
    # The setup screen.
    "page.setup.title": "Check your setup",
    "page.setup.lead": (
        "The tool checks each item below in order. It stops at the first item that fails."
    ),
    "page.setup.target": "Target",
    # Under the target list. The setup check refuses only these production names
    # (`profiles.looks_like_production`).
    "page.setup.target_note": (
        "Each target is a set of database settings in your profiles.yml file. "
        "Select your own development target. The tool stops at a target named prod, "
        "production or prd."
    ),
    # Under a target list of one target: there is nothing to select.
    "page.setup.target_note.one": (
        "Each target is a set of database settings in your profiles.yml file. "
        "Your file has one target, {name}. The tool stops at a target named prod, "
        "production or prd."
    ),
    "page.setup.check": "Check again",
    "page.state.title": "Give the production project map",
    "page.state.label": "The folder that holds manifest.json",
    "page.state.save": "Save",
    "page.state.empty": "Give the folder that holds manifest.json.",
    "guide.col.check": "Check",
    "guide.col.result": "Result",
    "guide.col.meaning": "What it means",
    "guide.result.ok": "OK",
    "guide.result.fail": "Not OK",
    "guide.result.skipped": "Not checked",
    # The home screen.
    "page.home.title": "What do you want to do?",
    "page.home.lead": "Select a job. The tool helps you step by step, the way your team works.",
    "page.home.start": "Start here",
    "page.home.not_yet": "Not in this version",
    # Parts that every guide page shows.
    # The page counter (spec 16.1.8): the number of the rail step, and on a
    # step of several pages the place of the page in that step, by the unit
    # of that step (`guide._STEPS`). No total while an answer can still add one.
    "guide.step.position": "Step {number} of {total}",
    "guide.step.number": "Step {number}",
    "guide.part.rule.position": "Rule {number} of {total}",
    "guide.part.rule.number": "Rule {number}",
    "guide.part.page.position": "Page {number} of {total}",
    "guide.part.page.number": "Page {number}",
    "guide.part.file.position": "File {number} of {total}",
    "guide.part.file.number": "File {number}",
    "guide.nav.next": "Next",
    "guide.nav.back": "Back",
    "guide.nav.done": "Go to the jobs",
    "guide.teach.new": "New term",
    "guide.teach.reminder": (
        "You saw this term before. Put the pointer on the word to read it again."
    ),
    "guide.col.folder": "Folder",
    "guide.col.purpose": "What it holds",
    "guide.col.files": "Files",
    "guide.col.prefix": "Name prefix",
    "guide.col.model": "Model",
    "guide.col.description": "Description",
    "guide.col.made_as": "Made as",
    "guide.no_description": "No description.",
    "guide.kind.source": "Raw table",
    "guide.kind.model": "Model",
    "guide.kind.snapshot": "Snapshot",
    "guide.kind.exposure": "Dashboard",
    # The bodies of the tour pages. One idea for each page.
    "page.tour.folders.lead": "Each row is one folder of the project. Most folders hold models.",
    # A project with no model yet (issue #98).
    "page.tour.folders.none": (
        "The project has no model yet. Your first model makes the first folder. "
        "The tool asks where it goes."
    ),
    "page.tour.folders.no_purpose": "The project gives no purpose.",
    "page.tour.folders.no_prefix": "No prefix.",
    "page.tour.folders.prefix_one": "One model only. The tool cannot tell the prefix yet.",
    # A folder whose models start with different prefixes, for example a marts
    # folder of fct_ and dim_ models. {prefixes} is the list, in name order.
    "page.tour.folders.prefix_several": "Not the same for each model: {prefixes}.",
    # Persona round 4, U5: the usual meaning of a prefix that the table names
    # (`prefix.USUAL_MEANINGS`). A team can use it in another way.
    "page.tour.folders.prefix_usual": "Usually, {prefix} starts the name of {meaning}.",
    "page.tour.folders.prefix_other_use": "Your team can use these prefixes in another way.",
    "page.tour.staging.lead": "These are the staging models of your team.",
    "page.tour.staging.none": "This project has no folder of staging models.",
    "page.tour.mart.lead": "These are the mart models of your team.",
    "page.tour.mart.none": "This project has no folder of mart models.",
    "page.tour.materialized.lead": (
        "dbt makes a view or a table from each model. Your team sets this for each folder."
    ),
    "page.tour.materialized.mixed": "Not the same for each model.",
    "page.tour.data_moves.lead": (
        "Data moves from left to right. Another tool loads the raw table. Each model "
        "makes a table or a view from the step before it."
    ),
    # The raw table of the chain is a seed table (issue #102).
    "page.tour.data_moves.lead_seed": (
        "Data moves from left to right. dbt loads the raw table from the file "
        "{seed}.csv of your project. Each model makes a table or a view from the step "
        "before it."
    ),
    "page.tour.data_moves.source_line": (
        "The model {model} names its raw table with source('{source}', '{table}')."
    ),
    "page.tour.data_moves.none": "The project has no chain from a raw table to a model.",
    "page.tour.ref.lead": (
        "The model {model} reads other models. Its file names each one in a ref() call."
    ),
    # The guide builds with defer (`dbtrun.dbt_command`, spec 15.1).
    "page.tour.ref.defer": (
        "The tool builds only your new models in your own schema. A ref() call to a model "
        "that is not in your schema reads that model in the production schema of your team."
    ),
    "page.tour.ref.none": "No model in the project reads another model.",
    "page.tour.rule.descriptions": "Each model has a description.",
    "page.tour.rule.key_tests": (
        "Each fct_ and dim_ model in {folder} has data tests on the columns that identify one row."
    ),
    "page.tour.rule.sources_declared": (
        "Each raw table is in a .yml file. A model reads it with source()."
    ),
    "page.tour.rule.folder_materialization": "Each model in {folder} is materialized as {value}.",
    "page.tour.rule.count": "The project follows this rule in {followed} of {total} places.",
    # What the page check says when a guide job breaks the one-page-one-thing rule.
    "guide.check.used_before_taught": "Page {page} uses {term}, but no earlier page teaches it.",
    "guide.check.unknown_term": "Page {page} names {term}, and the glossary has no such term.",
    "guide.check.redundant_use": (
        "Page {page} lists {term} as a used term, but the page teaches it."
    ),
    "guide.check.unknown_known_term": "The known term {term} is not in the glossary.",
    "guide.check.taught_twice": "Page {page} teaches {term}, but an earlier page teaches it.",
    "guide.check.duplicate_key": "The page key {page} is used more than once.",
    # What `dbtw web` says on the terminal when it cannot open the guide (exit 2).
    "cli.dialect.from_profile": (
        "The tool reads your SQL as {dialect} SQL, the type of your dbt profile. "
        "If your SQL comes from another database, give --dialect with its name."
    ),
    "cli.web.port_moved": (
        "Another program uses port {port}, so the guide uses a free port. "
        "The address is on the next line."
    ),
    "cli.web.port_in_use": (
        "Another program uses port {port}. Start the guide on another port, "
        "for example: dbtw web --port {free}"
    ),
    "cli.web.no_project": (
        "This folder is not a dbt project. Start dbtw web in the folder that holds "
        "dbt_project.yml, or give --project with that folder."
    ),
    "cli.web.sql_folder": (
        "{path} is a folder. The paste box of the guide takes one SQL file. "
        "Give the path of one .sql file."
    ),
    "cli.web.sql_not_utf8": (
        "The tool cannot read {path} as UTF-8 text. The paste box of the guide takes "
        "UTF-8 text. Save the file as UTF-8, then start dbtw web again."
    ),
}


class CopyError(Exception):
    """An error whose message is the copy text `key`, filled with `values`.

    A screen shows the error from `key` and `values`. It never reads the key
    back from the message, so an empty value cannot hide the key.
    """

    def __init__(self, key: str, **values: str) -> None:
        super().__init__(text(key, **values))
        self.key = key
        self.values: Mapping[str, str] = values


def text(key: str, **values: str) -> str:
    """The sentence for `key`, with its placeholders filled.

    Raises `KeyError` for a key that does not exist and for a placeholder that
    has no value, so a screen can never show a raw `{name}`.
    """
    return COPY[key].format(**values)


def count_key(key: str, count: int) -> str:
    """`key`, or its text for one (`<key>.one`) when `count` is 1.

    A text that counts a noun has a second text with the noun in the
    singular, so a screen never says "1 tests" (persona round 4, U11).
    """
    return f"{key}.one" if count == 1 else key


def pattern(key: str) -> re.Pattern[str]:
    """A regex that matches the rendered text of `key` from start to end.

    Each placeholder matches one or more characters. The fixed words match
    exactly.
    """
    parts: list[str] = []
    for literal, field, _spec, _conversion in string.Formatter().parse(COPY[key]):
        parts.append(re.escape(literal))
        if field is not None:
            parts.append(".+?")
    return re.compile("".join(parts), re.DOTALL)

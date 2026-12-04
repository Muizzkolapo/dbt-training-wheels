# dbt-training-wheels

Training wheels for dbt: takes the SQL you already write and turns it into dbt
models that match your project's existing conventions — explaining every step in
dbt's own terms, so the wheels can eventually come off.

**Status: ground-up rebuild in progress.** The design is being implemented slice
by slice; the previous proof-of-concept application is preserved at the
[`demo`](../../tree/demo) tag.

## What it remembers

Each conversion explains the dbt words it uses, where you meet them. After the
third time it has explained a word for a given project it stops repeating it:
the word is still named, and its meaning moves to the end of the report, so a
tenth conversion is about what is new rather than about what you already read
three times. The guide (`dbtw web`) reads the same record: it shows a short
reminder of such a word in place of its full meaning.

That is the only thing this tool keeps about you between runs. It is one plain JSON file
at `$XDG_STATE_HOME/dbtw/learned.json` (or `~/.local/state/dbtw/learned.json`),
holding a project path, a count of conversions, and how often each dbt word was
explained — **no SQL, and nothing about your data**. A `learned.json.lock`
beside it is held only while the file is being updated, so two runs at once
cannot lose each other's record. Delete the record to start the count again, or
pass `--no-remember` to `dbtw convert` to explain everything in full every time
and write nothing. The guide never writes the record; `dbtw web --no-remember`
makes it explain every word in full and ignore the record.

If that file cannot be read — damaged, unreadable, or written by a newer
version of this tool — the conversion still runs and still writes everything;
every word is explained in full, and the report says why. It is never
overwritten with what this run happened to understand.

## Writing into the same output directory again

Each write lists the files it produced in `.dbtw-written.json`, beside
`CONVERSION_REPORT.md` in the output directory. The next write into that
directory removes every listed file it no longer produces — for example a
model that an answer moved to another folder — and the report names each one.
It never removes a file this tool did not write. If you changed a listed file
since it was written, the write stops and names the file.

This tool does not commit or push. Copy the written files into your project.
Then commit and push them.

## Use the guide in your team's project

1. Open a terminal in the root folder of your dbt project. Run `dbtw web`.
2. Open the guide at `/guide/`. The guide runs a setup check before it shows anything.
3. The check tests seven things: dbt, the project, the connection, a safe target, `dbt parse`, the git root, and the production map.
4. The check refuses a target that looks like production. Choose a development target.
5. The production map is the `manifest.json` file of your last production run.
6. Your team may keep it in cloud storage or as a build artifact of the CI job. Download it to a folder.
7. Give that folder to the guide when it asks. The guide only reads the file.
   `~` is your home folder. A relative folder starts at the root folder of your project. The guide refuses a folder that has no `manifest.json`.
8. The tool writes its own settings in the `.dbtw/` folder of your project.
9. The tool adds `.dbtw/` to the local git exclude file. Your `.gitignore` does not change.
10. To add a model from a SQL script, run `dbtw web <script.sql>` in the root folder of your project.
    The guide opens the "Add a new model" job with the script in its paste box.
    Give one `.sql` file. The tool refuses a folder, because the paste box takes one file.
    The file must be UTF-8 text. The tool refuses another encoding, for example a UTF-16 export, with exit code 2.
11. Outside a dbt project, give the project folder: `dbtw web --project <folder>`.
    Without a project, `dbtw web` stops with exit code 2.
12. `dbtw convert` needs dbt-core and a profile, as the guide does.
    It runs `dbt parse` with the default target of the profile and reads the project from the map.
    When dbt cannot read the project, or the tool cannot read `dbt_project.yml` or `profiles.yml`,
    the command shows the setup text and stops with exit code 2.

NOTE: The tool needs dbt-core. Check 1 of the setup check fails when `dbt --version` shows `dbt-fusion`.
Then open the tool from the virtual environment where your team runs dbt-core.

## Development

```
pip install -e ".[dev]"
pytest -q
```

MIT licensed.

# Diagrams

See the [public data model](../../data-model.md) for the Mermaid entity relationship diagrams.

Each diagram in this folder is a draw.io file (`.drawio`) with a PNG export beside it. The PNGs carry the
diagram inside them, so draw.io can open and edit the PNG too.

| Diagram | Used in |
|---|---|
| [architecture](architecture.png) | Install guide, Operations guide |
| [data-flow](data-flow.png) | Executive summary, Feature summary, Admin guide |
| [db-logins](db-logins.png) | Operations guide |
| [setup-flow](setup-flow.png) | Install guide, Configuration guide |
| [report-flow](report-flow.png) | User guide, Moderator guide, Net control guide |
| [net-flow](net-flow.png) | Net control guide |
| [roles](roles.png) | Admin guide, Feature summary |

## Mermaid exhibits

Edit the `mermaid` block in the linked page. Preview the Markdown to check the result.

| Process | Exhibit |
|---|---|
| Account approval and agreements | [First sign-in](../user-guide.md#first-sign-in) |
| Choosing a moderation action | [Flagged reports](../moderator-guide.md#flagged-reports) |
| Selecting a radar station | [Automatic radar](../../map.md#automatic-radar) |
| Recovering a deployment | [Restore a site](../operations-guide.md#restore-a-site) |

## Editing draw.io diagrams

Open the `.drawio` file in draw.io (app.diagrams.net, or the desktop app), change it, save
it, then export the PNG again. With the desktop app on the command line, or its headless
Docker image:

```sh
cd docs/manuals/diagrams
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -w /data -v "$PWD":/data \
  rlespinasse/drawio-desktop-headless -x -f png -e -b 20 -s 1.5 -o architecture.png architecture.drawio
```

`-e` embeds the diagram in the PNG, `-s 1.5` scales it up for sharper text, and `-b 20`
adds a margin.

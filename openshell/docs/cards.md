# Approval cards

This page explains the cards the sandbox raises in a chat, what each answer does, and how long the
agent waits for it.

## When a card appears

When the sandbox refuses a folder or a website during a chat, the plugin raises one card in that
chat.

| Card | Raised when | What it covers |
|---|---|---|
| **Website access** | A program in the sandbox was refused a site | One host, on http and https, for any program in the sandbox |
| **Folder access** | A tool was refused a path | The nearest existing folder, with the access asked for: **Read only** or **Read and write** |
| A tool's card, for example "Web extract" | A tool of that category is used for the first time | Every service the category's tools use for this profile. The card names each host. |

A command that does not fail can still be refused a folder: `ls A; ls B` exits 0 when only `A` is
refused. Such a command raises the **Folder access** card when a line of its output says that
access was denied for a path the command itself named, and the host has that path outside the
sandbox's folders. Any other path in such a command's output is text and raises no card.

A **Folder access** card asks for the access the refused path needs:

- **Read and write** when the refusal says that a write was refused, or when the command writes to
  that path.
- **Read only** in every other case. A write to another path in the same command changes nothing.

A write from a script, a variable or code the agent runs is asked for in two cards. See
[Known issues](known-issues.md#a-write-from-a-script-or-from-code-is-asked-for-in-two-cards).

## Answer a card

| Answer | What it does |
|---|---|
| **Allow** | Grants it until the sandbox is switched off. It is not saved. |
| **Always allow** | After you confirm, saves it to the sandbox's stored policy. Hermes doesn't ask again for that folder or site in any chat. |
| **Deny** | Refuses it. You can add a reason, which the agent reads. |

## Tool categories

At switch-on the sandbox opens what the profile's model needs and nothing a tool needs.
The first time a tool of a category is used, one card asks for the whole category.

The categories are Web search, Web extract, Browser, Image generation, Video generation, Speech,
Connected apps and Remote terminal.

An Allow covers every service the category's tools use for this profile:

- the services Hermes's web tools use without a key (https, any program in the sandbox);
- the Nous tool gateway's host for the category, where the profile is signed in to Nous Portal;
- a web search service's own host, where the profile holds its key.

The approval is for the category.
It keeps working when the profile's settings send the tool to another of these services.

> [!NOTE]
> A service that fetches pages for a tool lets the agent read any public page.
> The cards for Web search, Web extract and Browser say so, and so does the grant's row on the
> Sandbox page.

Limits of a category approval:

- A host of the tool gateway that no category's tools ask for stays closed.
- No card opens another category's hosts.

## How long the agent waits

The agent waits for your answer.

| What happened | What is held | Longest wait |
|---|---|---|
| A tool call was refused and its result shows the refusal | That tool call | Two minutes |
| A program failed without printing a refusal (`curl -s`), or a command did not fail although a program or a folder in it was refused (`curl -s` piped into `head`; several folders listed in one command, one of them refused) | That tool call, once OpenShell's record shows a site it named refused, or the host has the refused path outside the sandbox's folders | Two minutes |
| A refusal shows in no tool result (the record comes later, or the command names no site) | The reply. The card comes from OpenShell's record a moment later, and the launcher pauses the reply. | 90 seconds |

Details:

- A host name alone never raises a card. OpenShell's own record must show the site refused.
- If nobody answers in time, the agent says what it needs and stops.
  An answer given later continues the reply.

## How an answer takes effect

The answer applies to the reply in progress.

| You allowed | What the plugin does | Usual time |
|---|---|---|
| A website | Stops the turn at the refused tool call, loads the rule into the running sandbox, and the chat continues by itself | A few seconds |
| A folder | Stops the turn, restarts the sandbox ("Restarting sandbox…"), and the chat continues by itself | 10 to 20 seconds |
| A tool category that uses a sign-in or a key | Restarts the sandbox, as for a folder | 10 to 20 seconds |
| A tool category that only uses services without a key | Loads into the running sandbox, as for a website | A few seconds |

Removing a tool category that uses a sign-in or a key restarts the sandbox the same way.

What you see meanwhile:

- While the launcher holds the turn, the desktop shows the reply as continuing.
  A message you send meanwhile is kept until the continuation has run.
- The chat continues whichever page of the window is open, and whether or not the window has
  focus.
- With no window connected for two minutes, the reply cannot go on.
  The chat then says "This reply stopped when the sandbox restarted. Send your message again."
  when it is next opened. The approval stands, so sending the request again raises no second card.

## See and remove what you allowed

The Sandbox page lists what you allowed from cards under **Allowed from chat**, each with
**Remove**.

- What you saved with **Always allow**, a tool category included, applies whenever the sandbox is
  on. It stays listed while the sandbox is off and can be removed there. Nothing restarts then.
- Removing a website: the sandbox can no longer reach it, and the agent is asked again next time.
- Removing a folder: the sandbox restarts without the folder when the current turn ends.

The **Activity** tab shows every answer you gave. See [Activity log](activity-log.md).

Open problems with cards are listed in [Known issues](known-issues.md#cards-and-replies).

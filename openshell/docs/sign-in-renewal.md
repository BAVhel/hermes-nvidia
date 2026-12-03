# Sign-in renewal

This page explains how the launcher keeps a provider sign-in current while the sandbox is on, and
what happens when a sign-in can no longer be renewed.

The basics of sign-ins are in [Provider sign-ins](sign-ins.md).

## When a sign-in is renewed

The launcher renews each sign-in in its host-only copy, with Hermes's own code:

- ahead of the token's expiry;
- at a moment no reply is streaming.

It then hands the current token to OpenShell.

## A reply that is streaming when a renewal is due

On Linux, OpenShell closes the sandbox's open connections whenever a credential's value is
replaced. The launcher therefore renews between replies.

When replies stream from the moment a renewal is due until shortly before the token expires, the
value is replaced anyway:

- The reply that is streaming is cut, and Hermes asks the model again by itself.
- The chat stays connected and shows no error. The text that had arrived can stay in the reply,
  followed by the new answer.

## A sign-in that the provider no longer renews

When the provider refuses to renew a sign-in, the launcher does not ask again.

- The Sandbox page shows "Sign-in expired" for that provider, with what to do.
- A notice with the same sentence comes up once in the window, whichever page is open.
- The agent gets a note with the chat's next message.

To fix it, see [An expired sign-in](sign-ins.md#an-expired-sign-in).

A sign-in that is shared with the default profile is one sign-in: it is signed out for that
profile too.

### What the sandbox does until then

A sandbox that restarts after the sign-in ended starts without it. Hermes in the sandbox reads as
not signed in to that provider, and the models on the profile's other sign-ins and keys keep
answering.

The same holds for a sign-in whose token ran out before it could be renewed.
Once it is renewed, the page asks for a restart, which hands it in again.

### What a chat shows

What a message shows once the provider no longer accepts the token is Hermes's own.
A chat can show either of these:

- The reply fails with Hermes's text for a rejected sign-in. The text names a sign-in command, and
  that command needs the sandbox off.
- "Provider temporarily unavailable", and Hermes retries for several minutes.

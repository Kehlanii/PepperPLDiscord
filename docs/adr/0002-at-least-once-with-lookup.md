# Deliver at least once, and look for an uncertain message before sending again

If the bot stops while sending, it cannot know whether Discord took the message. A lost deal is worse than a repeated one, so an uncertain delivery is never assumed sent: after the restart the bot looks for the deal in the recipient's channel and sends only if it is not there.

## Considered Options

- **At most once.** Never a repeat, but deals vanish without a trace. Alerts and flights did this before.
- **Always send again.** A repeat after most crashes.
- **Discord's nonce alone.** Discord compares nonces only for "the past few minutes", and both recorded reboots of the host took about an hour. It is still sent, as protection against quick repeats.

## Consequences

- If the bot may not read the channel's history, a crash can show a deal twice.
- Delivery history is never deleted. Deleting it after 30 days used to send listed deals again.

# Pepper Deals

Finds deals on Pepper.pl and delivers each one to the people and channels that asked for it, once and on time.

## Language

### Deals and where they come from

**Deal**:
An offer posted on Pepper, identified by its **Thread id**. A new title or address does not make it a new deal.
_Avoid_: Offer, item, thread

**Thread id**:
The number Pepper gives a **Deal** when it is posted and never changes.
_Avoid_: Link, URL, slug

**Feed**:
Pepper's public list of the newest **Deals** from all groups. It carries no **Temperature** and does not say which group a deal is in.
_Avoid_: RSS, news, stream

**Group feed**:
Pepper's public list of the newest **Deals** of one subject. It carries no **Temperature**.
_Avoid_: Group page, category page, listing

**Front page**:
Pepper's web page with the hottest **Deals** of all groups, the only place that shows **Temperature**.
_Avoid_: Hot list, main page

**Temperature**:
The votes on a **Deal** in degrees. Unknown for a deal from the **Feed** or a **Group feed**, which is not the same as zero.
_Avoid_: Score, votes, heat

**Blocked source**:
A **Feed**, **Group feed** or **Front page** that Pepper refuses to give the bot.
_Avoid_: Banned, down

**Unreadable source**:
A **Feed**, **Group feed** or **Front page** that answered, but in which most **Deals** lack something they must have.
_Avoid_: Empty page, quiet day

**Feed gap**:
A stretch of time in which **Deals** may have entered and left the **Feed** or a **Group feed** unseen.
_Avoid_: Missed poll

### Who wants what

**Alert**:
One person's standing wish to be told about **Deals** matching a **Phrase**, sometimes with a price cap.
_Avoid_: Watch, notification, subscription

**Phrase**:
The words of an **Alert**. It matches when each of them begins a word of the deal's title.
_Avoid_: Query, keyword

**Digest**:
A message to one channel, on a schedule, with the new **Deals** on one subject.
_Avoid_: Category, schedule, flight post

**Digest words**:
The words by which a **Digest** picks further **Deals** from the **Feed**, besides those of its **Group feed**.
_Avoid_: Filter, keywords

**Due run**:
A planned time of a **Digest** that has come and is not done. It stays due until it is done or the next one comes.
_Avoid_: Window, tick, cooldown

**Manual run**:
A preview of a **Digest** on request. It delivers nothing and completes no **Due run**.
_Avoid_: Force run

### Delivery

**Recipient**:
The person of an **Alert** or the **Digest** a **Deal** is meant for.
_Avoid_: User, channel, target

**Delivery**:
One **Deal** for one **Recipient**. There is one, whatever the number of matching **Phrases**.
_Avoid_: Notification, sent deal

**Uncertain delivery**:
A **Delivery** that was being sent when the bot stopped, so nobody knows whether it arrived.
_Avoid_: Failed delivery

**Expired delivery**:
A **Delivery** given up before it was sent: its **Deal** grew too old, ended on Pepper or can no longer be read.
_Avoid_: Dropped, skipped

### The owner

**Owner**:
The person who runs the bot, taken from the Discord application.
_Avoid_: Admin, administrator

**Notice**:
A message to the **Owner** that the **Feed** or the **Group feeds** stopped working, and one more when it is over.
_Avoid_: Alert, warning

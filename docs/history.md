# The Boring History/Old Men Arguing

[Back to the README](../README.md)

## IEM XMPP No Longer An Option
Historically, both the National Weather Service's NWSchat and Iowa Environmental Mesonet's IEMchat powered storm spotter chat operations. NWSchat was limited access, and IEMchat/Weather.IM Chat was generally reserved for spotters.

This system included near-realtime weather bulletins that all chat members could see and use in their coordination. Amateur Radio Net Control stations could use the Weather.IM chat bulletins live on air, because information arrived quickly.

Somewhere in 2022-2023, Iowa State staff chose to make all chats read-only, citing spam/various misbehavior. That left some groups without chat coordination.

## NWS and Spotter Groups Moved from XMPP to Slack

Here in Alabama, ABC 33/40 Skywatcher chat had been in Slack first. In 2022-2023, ALERT moved next. NWS BMX set up a backup due to NWSchat being unstable during weather events, and had their hands slapped for doing it. A local weather personality made a little post about it. Next thing we knew, NWSchat 2.0 became a project, which ultimately ended up with NWS using Slack nationally.

## Non-NWS Slack Integrations
At first, the only options were:
1. **Twitter/X feeds from IEMbot** (same Iowa State people). However, this would fail, because the algorithm started to become hostile to bot activity. Mr. Herzmann would routinely post his displeasure about it on X/Twitter.
2. **IEM Bot Weather Alerts Slack App** Syndication app, which replicated some features the old IEMbot had, but for Slack and others. [See: Iowa State](https://mesonet.agron.iastate.edu/projects/iembot/). It didn't offer a lot of options to customize with new Slack features.
3. **Matterbridge. Run it on a VM. Sign into Weather.IM chat, and it replicates instantly to the Slack chat.** The VM would have to act as a user, and often would get de-authenticated after some months. Still relied on IEM data. If IEM wasn't accessible, same single point of failure.

## Politics
*ARES vs Skywarn. Ham vs NonHam. Old vs New. Hang on, weren't we SUPPOSED to be on the SAME TEAM?*

I've been a licensed amateur radio operator since 2008, when I lived in Springfield, MO, as a part of Southwest Missouri Regional Skywarn. I returned to the Birmingham, AL area in 2012, eventually becoming a part of a similar team, the ALabama Emergency Response Team (ALERT). Both organizations were being effective at supporting their served agencies.

Over the years, nationally and locally, our hobby in a gradual cultural slippage. Someone would misbehave, and make it untenable to continue with organizations - or someone would get authority and then misuse it.

There were also incidents where individuals in the hobby said or did things which called into question whether or not the hobby was safe or family friendy. This was a direct result from a failure to self-police, to protect the younger/newbies in the hobby.

### Ultimately, there are certain principles that everyone follow, because everything else is downstream.

*From Casey Benefield, NZ2O:*
>I believe in a return to these core principles, for amateur radio:
>https://www.arrl.org/amateur-code
>https://www.arrl.org/operating-ethics

>I believe in a return to these core principles, in our nation:
>https://constitutioncenter.org/the-constitution/full-text

# Solution
**Solution to Fix Politics: No organization owns this app.**

This is an app that anyone could use to integrate into Slack's free workspaces. It could be a Skywarn CB, GMRS, Amateur Radio, or just a neighborhood group.

No vendor lock in. You aren't stuck with AWS, Google, Microsoft.

**I resolved to create this app with a goal in mind:
Storm spotting and radiosport should be shared, cooperative pursuit.**

I've seen the best side of humanity in our hobbies, as a service: everyday operators who just want to be useful, sharpen their skills, and help their community when the weather turns bad, too often overshadowed by the weirdo types.

Storm Spotter Suite is my attempt to serve the amateur radio and weather-spotting community at large — not any single club, agency, or brand — with tooling that makes running a weather net or a spotting effort more efficient. It's built for operators still faithful to the traditional Amateur's Code that good hams have followed for generations: considerate, loyal, progressive, friendly, balanced, and patriotic. If that's how you operate, this tool is for you.

It's also why this project stays deliberately independent of any one organization's brand or control — see [Trademarks](trademarks.md). The tool should serve the community, not answer to a single group's politics.

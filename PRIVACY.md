# Privacy policy

*Daily Game Score Keeper. Last updated December 29, 2026.*

The bot keeps score of the daily puzzles people post in a Discord server, so it keeps your
Discord user ID with the results you post. It is never sold, used for advertising or used to
train AI, and you can delete it yourself at any time with `/settings`.

This covers the Discord bot called Daily Game Score Keeper, run by
[floatyboat](https://github.com/floatyboat). Its code is
[public](https://github.com/floatyboat/daily-game-scorekeeper) and anybody can run a copy of
their own. A copy is its owner's to answer for, and isn't covered here.

## What it keeps

| What | Why | How long |
|---|---|---|
| **Your results.** Your Discord user ID with each puzzle result you post, its day and the points it earned, and the streaks and totals they add up to | The scoreboard, the leaderboard and `/stats` | Until you delete it, or 30 days after the bot is removed from the server |
| **Your choices on `/settings`**, and whether you've been shown the introduction | To do as you asked, and not introduce itself twice | The same |
| **Games you suggest.** The name, link and result you send with `/suggest`, with your user ID and the server's | To add the game, and to thank you in that server once it's there | The same. A copy that mentions you and names the server is also posted in the developer's own Discord channel, and stays there until you ask for it to go |
| **The server's settings.** Its ID, the channels it picked and what else was set in `/setup` | To run there | Until 30 days after the bot is removed |
| **Logs.** Each command, button and form used, what was chosen in it, when and where, with your user ID and username | To fix problems, and to see what gets used | 30 days |

Backups are kept for 35 days, so what has been deleted is gone from those 35 days later.

## What it reads and doesn't keep

- **Messages in the channels a server has picked for scores.** It looks through them for
  puzzle results and keeps only the results. It doesn't read messages anywhere else. Discord
  does tell it when somebody posts in another channel it can see, and who, but without the
  text unless they mention the bot. It keeps nothing of those, and takes no notice of them
  except to put the live scores and the leaderboard back at the bottom of their channels.
- **The names and profile pictures of a server's members.** They go on the pictures it posts,
  and tell it whose grid is whose in a picture from the Wordle app.

## Who sees it

- **Your server.** The bot posts results, points and streaks in the channels the server has
  picked, and shows them to anyone there who asks for them. Only you are shown your `/stats`.
- **The developer**, to run, test and fix the bot. Testing a change posts copies of servers'
  boards in the developer's own Discord channel, and they stay there until you ask for them
  to go. Once a year the developer also makes a recap for each regular player on their own
  computer, sends it by DM, and then deletes the files.
- **Amazon Web Services**, which runs the bot and stores its data, encrypted, in the United
  States.
- **Discord**, which carries everything the bot reads and posts, under
  [its own privacy policy](https://discord.com/privacy).

Nobody else gets it, unless the law leaves no choice.

## Deleting your data

Run `/settings` in a server that has the bot and press **Delete my data**. You can delete what
is kept about you in that server, or in every server that has the bot, including any you've
left.

- You're off the scoreboards and your data is erased, usually within the hour. Backups and
  logs run out as above.
- You stop being counted too. The results you've posted are still in the channel, and would
  be read straight back in otherwise. For that your user ID stays on a list of people not to
  count, and nothing else does. The same page takes you off the list again, starting from
  zero.
- Boards already posted in a channel stay there like any other message, for the server's
  admins to delete. Other players keep the points they were given.

Leaving a server doesn't delete anything, so do this before you go, or choose **Delete
everywhere** in any other server that has the bot. One of your own will do, or
[ask](#contact) if you can't get to `/settings` at all.

**If you run a server**, removing the bot deletes everything about the server and everyone in
it after 30 days. Added back before then, it picks up where it left off.

If the bot ever shuts down, everything it keeps is deleted.

## Your rights

You can ask what is kept about you, get a copy of it, or have a mistake put right: see
[Contact](#contact). Where a law like the GDPR covers you, the legal basis for keeping it is a
legitimate interest, which is to keep the score of a game you've chosen to join. You can object
to that, which is what **Delete my data** is for, and you can complain to your data protection
authority.

## Age

You have to be old enough to use Discord, which means at least 13, or older where the law says
so. The bot isn't meant for anyone younger.

## If something goes wrong

If anyone gets at this data who shouldn't, the developer will tell Discord and the people it
concerns as soon as they can.

## Changes

Changes are made on this page, with a new date at the top, and
[its history](https://github.com/floatyboat/daily-game-scorekeeper/commits/master/PRIVACY.md)
shows every one of them.

## Contact

[Open an issue](https://github.com/floatyboat/daily-game-scorekeeper/issues/new) on GitHub.
Issues are public, so leave out anything private, and say if you'd rather talk on Discord.

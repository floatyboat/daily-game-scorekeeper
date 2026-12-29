No spaghetti code, this is a public repository that potential jobs will look at.
Per-game config goes in the game's `GameSpec` in `src/game_parser.py`, never in a list of games or a check for one elsewhere.
After code changes, run the test event for all servers and let it post: `dotenv run -- python3 src/lambda_function.py` sends every server's board to `TEST_CHANNEL_ID` on the dev server. Then report, server by server, how the change altered its board.

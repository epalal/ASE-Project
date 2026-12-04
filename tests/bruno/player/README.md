# Player Service - Bruno component tests

Run order is the file number: later requests use variables set by earlier ones
(`usernameP`, `playerId`, `lockUser`, ...). Every run creates NEW random players,
so the collection can be run again without resetting the database.

    # Player Service alone (compose.player.yaml up)
    cd tests/bruno
    bru run player --env-var playerUrl=https://localhost:5001 --cacert ca.pem

    # To stop the container from running:
    # First it is needed to go back to the main folder
    cd ../.. 
    docker compose down -v (con il nome del container)
Notes
- Through the gateway `/account` and `/auth` are limited to 20 per minute per address
  (each route): run the collection once per minute.
- Body-shape errors (no body, a list) are answered by the gateway with `invalid_request`
  and by the service with `invalid_input`: those two requests accept both.
- The lockout lasts 60 s; it is tied to a fresh user, so it does not affect other requests.

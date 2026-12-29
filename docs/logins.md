# Logins, people and other devices

## Logins (with Docker)

MedVault asks for a login, and whoever runs it makes them. There is no public sign-up.

1. Look up the admin password, which was made for you at the first start:

       docker compose exec keycloak cat /secrets/admin_password

2. On this PC, open http://127.0.0.1:8780/auth/admin/ and sign in as `admin` with it.
3. Choose the realm **medvault**, then **Users** > **Add user**. Type a username and press **Create**.
   Under **Credentials**, set a password. Leave **Temporary** on to have them choose their own.
4. Open **http://127.0.0.1:8765** and sign in.

**Sign in yourself first.** The first login gets all the scans that are already in MedVault, and is
the server's owner: the only one who can import from folders on the server.

- **People and logins are different things.** One login can keep the records of several people, such as
  your children or parents, who don't need a login themselves. Add and switch people at the top left.
  Under **Manage people** you can share somebody with another login, by username.
- **Two-step codes** can be turned on for a user in the admin screen: under **Required user actions**,
  choose **Configure OTP**.
- **Somebody lost their login, or the wrong one signed in first?** Give their people to another login,
  which must have signed in once:

      docker compose exec app python -m medvault.admin list
      docker compose exec app python -m medvault.admin give "Emma" anna
      docker compose exec app python -m medvault.admin owner anna

- **The login protects the dashboard, not the disk.** The files aren't encrypted, so whoever can read
  this PC's disk or Docker's volumes can read the records.

**Only you, on this PC?** Run it without a login. It then answers this PC only:

    docker compose -f docker-compose.yml -f docker-compose.nologin.yml up -d --build

## Other devices at home

### With Docker

Put MedVault behind your own HTTPS reverse proxy, pointed at
`127.0.0.1:8765`, and set the address people open in `.env`, for example
`MEDVAULT_PUBLIC_URL=https://medvault.example`. The admin screens stay on this PC.

### With start.bat

MedVault's window shows the address to open, such as `http://192.168.1.20:8765`, and
the password it asks for there. A device stays signed in for 30 days.
- **Everybody with the password sees every profile** and can change and delete things. For a login per person, use
  [Docker](install.md#with-docker-recommended).
- **Your own password:** set `MEDVAULT_HOME_PASSWORD` in `config.env`. **Only this PC:** set `MEDVAULT_HOST=127.0.0.1` there.
- **It doesn't open?** Windows asks once whether Python may use the network: allow it. A VPN on either device, or a guest
  Wi-Fi, can also keep them apart.
- **It isn't encrypted** (`http`), so use it only on a network you trust, and don't forward the port on your router.

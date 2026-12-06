# Putting KVRaft online

There are two recruiter-facing links:

| Link | What it is | Hosting | Cost |
|---|---|---|---|
| **Playground** | The real KVRaft Python code compiled to WebAssembly and running in the visitor's browser. Visitors crash nodes, split the network and write data. | Netlify (static) | Free, always up |
| **Live cluster** | 3 real Raft servers plus the dashboard. Visitors enter as guests, run load tests and cut a server off the network. | A small cloud VM | Free tier, or a few dollars a month |

Put the **Playground** link on your résumé: it can't go down and needs no upkeep. Link the **Live cluster** from the Playground and your portfolio as the "it's real" proof.

---

## 1. Playground on Netlify (about 10 minutes)

1. Push this repository to GitHub.
2. In Netlify, choose **Add new project → Import an existing project → GitHub** and pick the repo.
3. Set **Base directory** to `playground`. Netlify reads the build command, publish directory and security headers from `playground/netlify.toml`.
4. Deploy. Your site will be at `https://<name>.netlify.app`. Change the name under **Site configuration → Change site name**, for example `kvraft-yourname`.
5. Edit `playground/src/config.ts` with your repository URL (and the live cluster URL once step 2 is done), then push. Netlify redeploys automatically.

Check it: open the site and press **F12 → Console**. There should be no errors. **securityheaders.com** should give the site an **A** grade.

> The portfolio site deploys the same way: base directory `portfolio` (it has its own `vercel.json` and `public/_headers`).

---

## 2. Live cluster on a cloud VM (about 45 minutes)

### 2.1 Get a server

**Oracle Cloud Always Free** includes an Arm VM with up to 4 cores and 24 GB of memory at no cost:

- Sign up at cloud.oracle.com. A card is needed to verify your identity; Always Free resources are not charged.
- Create a compute instance:
  - Image: **Ubuntu 24.04**
  - Shape: **Ampere, VM.Standard.A1.Flex**, 2 OCPUs and 12 GB of memory is plenty
  - Add your SSH public key
- If you see **"Out of capacity"**, retry later or pick another availability domain. Free Arm capacity is popular.
- In the instance's **Virtual cloud network → Security list**, add ingress rules for **TCP 80** and **TCP 443** from `0.0.0.0/0`.

Any Ubuntu VPS works the same way (Hetzner, AWS Lightsail, a DigitalOcean droplet, and so on).

### 2.2 Get a domain name (free)

HTTPS certificates need a domain name.

1. Sign in at **duckdns.org** with GitHub.
2. Create a subdomain, for example `kvraft-yourname`.
3. Set its IP to your VM's public IP.

You now have `kvraft-yourname.duckdns.org`.

### 2.3 Install and start

```bash
ssh ubuntu@<your-vm-ip>
git clone https://github.com/amannraj0/Kvraft && cd kvraft
sudo deploy/cloud/setup.sh kvraft-yourname.duckdns.org you@example.com
```

The script:

- installs Docker
- opens ports 80 and 443
- creates the cluster's private certificate authority and moves its key out of the deployment
- asks you for an admin password
- starts 3 Raft nodes, the dashboard and Caddy, which fetches a Let's Encrypt HTTPS certificate automatically

Open `https://kvraft-yourname.duckdns.org`. Visitors see **Explore the live cluster**; you can still use **Admin sign-in** with your password.

### 2.4 What visitors can and can't do

| Guests can | Guests can't |
|---|---|
| See everything on the dashboard, read any key | Write outside keys starting with `guest:` |
| Create or edit up to 500 `guest:` keys (1 KB each) | Run load tests over 8 clients or 15 s, or more than once every 20 s across all visitors |
| Cut one server off the network for up to 15 s (once every 20 s across all visitors) | Crash, stop or reconfigure anything, or reach the servers directly |

- **Automatic reset:** guest and load-test data are wiped every 30 minutes.
- **Private servers:** the Raft nodes and the dashboard aren't exposed to the internet; only Caddy (ports 80/443) is.
- **Narrow chaos permission:** the "cut off" failure test uses a separate `admin-dashboard` certificate that can only call that one RPC.

### 2.5 Keep it healthy

```bash
cd kvraft
docker compose -f deploy/docker-compose.yml -f deploy/cloud/docker-compose.public.yml --profile dashboard ps      # status
docker compose -f deploy/docker-compose.yml -f deploy/cloud/docker-compose.public.yml --profile dashboard logs -f # logs
git pull && sudo deploy/cloud/setup.sh kvraft-yourname.duckdns.org you@example.com                                 # update
sudo apt-get update && sudo apt-get upgrade -y                                                                     # OS patches, monthly
```

- Containers restart automatically after a reboot.
- If the VM is reclaimed or you stop paying, the résumé link (the Playground) keeps working.

### 2.6 Link everything together

- **`playground/src/config.ts`:** set `liveCluster` to `https://kvraft-yourname.duckdns.org`.
- **`portfolio/index.html`:** link the Playground and the live cluster from the KVRaft case study.
- **Résumé:** `KVRaft — Raft-based replicated KV store (Python, Go, Java) · Live demo: kvraft.netlify.app · GitHub`.

# Hybrid deployment: Railway and AWS ECS

The API, dashboard, PostgreSQL and Redis run on Railway. The workers and edge simulator run on AWS ECS Fargate and reach Railway's database and Redis over the internet. This works because the API never talks to the edge nodes: it writes to the database, and the workers act on it.

Cost: about $25 to $30 a month on AWS, plus Railway's Hobby plan ($5 a month) and usage.

## 1. Railway

1. Push this repository to GitHub.
2. In Railway, create a project in the **US East** region. Add **PostgreSQL** and **Redis**.
3. On each database, open **Settings > Networking** and turn on **Public access**. Copy `DATABASE_PUBLIC_URL` and `REDIS_PUBLIC_URL` from their Variables tabs. You need them for AWS.
4. Make two random keys, and keep them somewhere safe:
   ```
   openssl rand -hex 24   # access key
   openssl rand -hex 24   # master key
   ```
5. Add a service from your GitHub repository. Railway builds the Dockerfile. Set these variables:

   | Variable | Value |
   |---|---|
   | `CERTMESH_ENV` | `production` |
   | `CERTMESH_DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |
   | `CERTMESH_REDIS_URL` | `${{Redis.REDIS_URL}}` |
   | `CERTMESH_API_KEY` | your access key |
   | `CERTMESH_MASTER_KEY` | your master key |

6. Under the service's **Settings > Networking**, generate a domain on port **8000**. Open it and sign in with the access key.

## 2. AWS

Needs Terraform, the AWS CLI signed in to your account, and Docker. Set an AWS Budget alert first.

1. Copy the settings file:
   ```
   cp infra/terraform/example.tfvars infra/terraform/my.tfvars
   ```
2. In `my.tfvars`, set:
   ```
   size                  = "hybrid"
   external_database_url = "the DATABASE_PUBLIC_URL from Railway"
   external_redis_url    = "the REDIS_PUBLIC_URL from Railway"
   master_key            = "the same master key you set on Railway"
   ```
   The master key must match exactly, or workers cannot renew certificates. `my.tfvars` is in `.gitignore`; never commit it.
3. Deploy, load the data and measure:
   ```
   scripts/aws-demo.sh up
   scripts/aws-demo.sh seed
   scripts/aws-demo.sh benchmark
   ```
4. On the Railway dashboard, the **Jobs** page should list the ECS workers.

`benchmark` uses a separate database on Railway's server, so the live data is untouched. To stop the AWS charges, run `scripts/aws-demo.sh down`. Railway keeps running until you remove it there.

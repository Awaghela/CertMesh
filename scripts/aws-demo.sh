#!/usr/bin/env bash
# Deploy CertMesh to AWS for a short demo, measure it there, then delete it so charges stop.
#
#   scripts/aws-demo.sh up         build and push the image, create everything (about 15 minutes)
#   scripts/aws-demo.sh seed       load 5,000 synthetic certificates into the live dashboard
#   scripts/aws-demo.sh benchmark  run the benchmark as an ECS Fargate task against RDS and
#                                  ElastiCache, and save the result to certmesh/data/benchmark.json
#   scripts/aws-demo.sh down       delete everything
#
# Needs terraform, the AWS CLI (signed in to your account) and Docker.
# Settings come from infra/terraform/my.tfvars, or the file named in $TFVARS.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TF="$ROOT/infra/terraform"
VARS="${TFVARS:-$TF/my.tfvars}"

fail() { echo "$*" >&2; exit 1; }
need() { for c in "$@"; do command -v "$c" >/dev/null || fail "Install $c first."; done; }
tf() { terraform -chdir="$TF" "$@"; }
out() { tf output -raw "$1"; }
setting() {  # setting NAME DEFAULT: read a value from the tfvars file
  local value
  value=$(sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$VARS" | head -n 1)
  echo "${value:-$2}"
}

run_task() {  # run_task OVERRIDES_JSON: start a one-off task, print its ARN
  aws ecs run-task --region "$(out region)" --cluster "$(out cluster)" --launch-type FARGATE \
    --task-definition "$(out worker_task)" --network-configuration "$(out seed_network)" \
    --overrides "$1" --query 'tasks[0].taskArn' --output text
}

finish() {  # finish TASK_ARN: wait for the task to stop, print its exit code
  aws ecs wait tasks-stopped --region "$(out region)" --cluster "$(out cluster)" --tasks "$1"
  aws ecs describe-tasks --region "$(out region)" --cluster "$(out cluster)" --tasks "$1" \
    --query 'tasks[0].containers[0].exitCode' --output text
}

logs_hint() { echo "Logs: CloudWatch group $(out log_group), stream worker/worker/${1##*/}"; }

[ -f "$VARS" ] || fail "Create $VARS first: cp $TF/example.tfvars $VARS, then set allowed_cidrs to your own address."

case "${1:-}" in
  up)
    need terraform aws docker
    region=$(setting region us-east-1)
    name=$(setting name certmesh)
    tag="v$(date +%Y%m%d%H%M)"  # image tags cannot be reused, so each push gets a new one
    tf init -input=false
    echo "Step 1 of 3: create the image repository."
    tf apply -var-file="$VARS" -var image_tag="$tag" -target=aws_ecr_repository.app
    repo=$(aws ecr describe-repositories --region "$region" --repository-names "$name" \
      --query 'repositories[0].repositoryUri' --output text)
    echo "Step 2 of 3: build and push the image."
    aws ecr get-login-password --region "$region" |
      docker login --username AWS --password-stdin "${repo%%/*}"
    docker build --platform linux/amd64 -t "$repo:$tag" "$ROOT"
    docker push "$repo:$tag"
    echo "Step 3 of 3: create everything else. This takes about 15 minutes, mostly the database."
    tf apply -var-file="$VARS" -var image_tag="$tag"
    echo
    echo "Deployed. Next: scripts/aws-demo.sh seed"
    dashboard=$(out dashboard_url)
    if [ "${dashboard#http}" != "$dashboard" ]; then
      echo "Dashboard:  $dashboard"
      echo "Access key: terraform -chdir=infra/terraform output -raw api_key"
      echo "Remember:   scripts/aws-demo.sh down when you are finished. It costs about \$3 a day."
    else
      echo "Workers are running on ECS. Open your Railway dashboard; the Jobs page lists them."
      echo "This hybrid setup costs about \$1 a day. Remove it with: scripts/aws-demo.sh down"
    fi
    ;;

  seed)
    need terraform aws
    echo "Loading 5,000 certificates and 120 edge nodes. Takes a few minutes."
    arn=$(run_task '{"containerOverrides":[{"name":"worker","command":["seed"]}]}')
    code=$(finish "$arn")
    [ "$code" = "0" ] || fail "Seeding failed (exit code $code). $(logs_hint "$arn")"
    echo "Done. Open $(out dashboard_url)"
    ;;

  benchmark)
    need terraform aws
    echo "Running the benchmark on a 2 vCPU Fargate task. Takes 3 to 5 minutes, longer in hybrid mode."
    overrides='{"cpu":"2048","memory":"4096","containerOverrides":[{"name":"worker",
      "command":["benchmark"],"environment":[{"name":"CERTMESH_BENCH_MACHINE",
      "value":"AWS ECS Fargate task (2 vCPU) with RDS PostgreSQL and ElastiCache Redis"}]}]}'
    arn=$(run_task "$overrides")
    code=$(finish "$arn")
    result=$(aws logs get-log-events --region "$(out region)" --log-group-name "$(out log_group)" \
      --log-stream-name "worker/worker/${arn##*/}" \
      --query "events[?starts_with(message, 'BENCHMARK_RESULT_JSON ')].message | [0]" --output text)
    [ -n "$result" ] && [ "$result" != "None" ] ||
      fail "The benchmark did not report a result (exit code $code). $(logs_hint "$arn")"
    echo "${result#BENCHMARK_RESULT_JSON }" > "$ROOT/certmesh/data/benchmark.json"
    echo "Saved to certmesh/data/benchmark.json"
    [ "$code" = "0" ] || fail "Some checks failed. The result shows which. $(logs_hint "$arn")"
    echo "Every check passed. Rebuild locally (docker compose up --build) to show it on the Metrics page."
    ;;

  down)
    need terraform
    tf destroy -var-file="$VARS" -var image_tag=unused
    echo "Everything is deleted. Check the AWS Billing console in a day to confirm charges stopped."
    ;;

  *)
    sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
    ;;
esac

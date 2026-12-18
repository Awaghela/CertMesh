region            = "us-east-1"
image_tag         = "v1"
allowed_cidrs     = ["203.0.113.7/32"] # replace with your own address
size              = "small" # or "standard"
high_availability = false
# certificate_arn = "arn:aws:acm:..."

# Hybrid: workers and edge simulator on AWS, API, PostgreSQL and Redis on Railway.
# size                  = "hybrid"
# external_database_url = "postgresql://postgres:...@....proxy.rlwy.net:12345/railway"
# external_redis_url    = "redis://default:...@....proxy.rlwy.net:23456"
# master_key            = "the same CERTMESH_MASTER_KEY you set on Railway"

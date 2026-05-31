"""Quick test script — scans Twitter via official API, no Telegram.

Usage:
    python test_twitter.py
"""

import asyncio
import logging
import sys
import os

# Fix Windows console encoding for emoji support
if sys.platform == "win32":
    os.system("")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)


async def test_twitter_scan():
    """Login to Twitter via Tweepy API and run a quick search."""
    from config import config
    from analyzer.legitimacy_scorer import LegitimacyScorer

    print("\n" + "=" * 60)
    print("🔍  TWITTER API SCANNER TEST")
    print("=" * 60)

    # --- Use Tweepy (official API) ---
    bearer_token = config.twitter_bearer_token
    if not bearer_token:
        print("❌ No TWITTER_BEARER_TOKEN found in .env")
        return

    print(f"\n📡 Connecting to Twitter API v2...")
    print(f"   Bearer token: {bearer_token[:20]}...{bearer_token[-10:]}")

    try:
        import tweepy
        client = tweepy.Client(
            bearer_token=bearer_token,
            wait_on_rate_limit=True,
        )
        print("✅ API client initialized!\n")
    except Exception as e:
        print(f"❌ Failed to initialize API client: {e}")
        return

    # 2. Test with a single search query
    test_queries = [
        '"crypto giveaway" -is:retweet lang:en',
        '"airdrop" (crypto OR token) -is:retweet lang:en',
        '"free crypto" OR "win crypto" -is:retweet lang:en',
    ]

    all_tweets = []

    for i, query in enumerate(test_queries, 1):
        print(f"🔎 Query {i}/{len(test_queries)}: {query}")
        try:
            response = client.search_recent_tweets(
                query=query,
                max_results=10,
                tweet_fields=["created_at", "public_metrics", "author_id", "entities"],
                user_fields=["name", "username", "public_metrics", "verified", "created_at"],
                expansions=["author_id"],
            )

            if response.data:
                # Build user lookup
                users_map = {}
                if response.includes and "users" in response.includes:
                    for user in response.includes["users"]:
                        users_map[str(user.id)] = user

                for tweet in response.data:
                    author = users_map.get(str(tweet.author_id))
                    metrics = tweet.public_metrics or {}
                    author_metrics = (getattr(author, "public_metrics", {}) or {}) if author else {}

                    tweet_data = {
                        "tweet_id": str(tweet.id),
                        "text": tweet.text or "",
                        "author_username": getattr(author, "username", "") if author else "",
                        "author_name": getattr(author, "name", "") if author else "",
                        "author_followers": author_metrics.get("followers_count", 0),
                        "author_following": author_metrics.get("following_count", 0),
                        "author_verified": bool(getattr(author, "verified", False)) if author else False,
                        "author_created_at": (
                            author.created_at.isoformat()
                            if author and hasattr(author, "created_at") and author.created_at
                            else ""
                        ),
                        "tweet_created_at": (
                            tweet.created_at.isoformat()
                            if hasattr(tweet, "created_at") and tweet.created_at
                            else ""
                        ),
                        "likes": metrics.get("like_count", 0),
                        "retweets": metrics.get("retweet_count", 0),
                        "replies": metrics.get("reply_count", 0),
                        "urls": [],
                        "hashtags": [],
                        "tweet_url": f"https://x.com/{getattr(author, 'username', '')}/status/{tweet.id}",
                    }
                    all_tweets.append(tweet_data)

                print(f"   ✅ Found {len(response.data)} tweet(s)")
            else:
                print(f"   ⚠️  No results")

        except tweepy.errors.Forbidden as e:
            print(f"   ❌ ACCESS DENIED: Your API tier doesn't support search.")
            print(f"      Error: {e}")
            print(f"\n   💡 The free Twitter API tier is write-only.")
            print(f"      You need the Basic tier ($100/mo) for search access.")
            print(f"      Or we can switch to an alternative approach.\n")
            return
        except tweepy.errors.Unauthorized as e:
            print(f"   ❌ UNAUTHORIZED: Check your Bearer Token.")
            print(f"      Error: {e}")
            return
        except Exception as e:
            print(f"   ❌ Error: {e}")
            continue

    print(f"\n📊 Total tweets collected: {len(all_tweets)}")

    if not all_tweets:
        print("No tweets found.")
        return

    # 3. Score each tweet
    scorer = LegitimacyScorer()
    legit_count = 0
    scam_count = 0
    suspicious_count = 0

    print("\n" + "━" * 60)
    for i, tweet in enumerate(all_tweets[:15], 1):
        result = scorer.score(tweet)

        if result.verdict == "LEGIT":
            emoji = "✅"
            legit_count += 1
        elif result.verdict == "SUSPICIOUS":
            emoji = "⚠️"
            suspicious_count += 1
        else:
            emoji = "🚫"
            scam_count += 1

        text_preview = tweet["text"][:100].replace("\n", " ")
        print(f"\n{emoji} [{result.total_score}/100] {result.verdict}")
        print(f"   @{tweet['author_username']} ({tweet['author_followers']:,} followers)")
        print(f"   \"{text_preview}...\"")
        print(f"   🔗 {tweet['tweet_url']}")

        if result.flags:
            print(f"   🚩 Flags: {', '.join(result.flags[:3])}")

        if result.expires_at:
            print(f"   ⏳ Expires: {result.expires_at}")

    print("\n" + "━" * 60)
    print(f"\n📊 SUMMARY")
    print(f"   Total:        {len(all_tweets)}")
    print(f"   ✅ Legit:      {legit_count}")
    print(f"   ⚠️  Suspicious: {suspicious_count}")
    print(f"   🚫 Scam:       {scam_count}")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(test_twitter_scan())

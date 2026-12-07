-- HP1: a new household gets the onboarding guide once, on its first message, and kv.guide_sent records that.
-- Households that already have members or orders were onboarded before the guide existed, so they are marked
-- as sent here and never get it. A brand-new file (cartmates.admin add-household) has neither, so it stays unset.
INSERT OR IGNORE INTO kv (key, value)
SELECT 'guide_sent', 'existing household (migration 012)'
WHERE EXISTS (SELECT 1 FROM members) OR EXISTS (SELECT 1 FROM orders);

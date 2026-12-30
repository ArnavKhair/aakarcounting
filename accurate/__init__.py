"""Higher accuracy: finding and counting vehicles exactly as v1.4.4 did.

This is a copy of v1.4.4's code, with only its imports pointed here. It looks at
every frame of every video. It is used when "Higher accuracy" is switched on, on the
first page.

DO NOT EDIT. New ideas go into core/ and models/, which are used when the switch is
off. That way there is always a version to compare them with, and one that counts as
it always did. tests/test_accurate.py fails if a file in here changes.
"""

### Fixed
- With a Date filter, Explore and its Sessions page now find Drains and Opportunities over the filtered days, as `drains show` does for the same Period, instead of over all time. So an item not used in those days, nor in the 30 days up to the last one, is an Unused startup item there too. Dates with gaps between them are judged as one Period, from the first to the last.

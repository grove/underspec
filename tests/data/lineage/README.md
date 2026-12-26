# Archive export
The exporter writes up to 12 requested data rows per call. Input n is an integer from 0 through 12, notes is Boolean.
The archive has room for eight entries total. The exporter always writes one manifest and writes one extra entry when notes is true.
Return the greatest number of requested data rows that fit. A data row consumes one entry. A partially filled archive is fine.
The preview accepts note as None or a string. None has no note entry. Nonempty strings have one. Use the export service policy for an empty string.

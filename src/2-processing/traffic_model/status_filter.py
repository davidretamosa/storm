"""Filter of requests by HTTP response code."""


def successful_rows(df):
    """Rows the application accepted (2xx) and rows without a response code.

    If the log does not have the `status` column, or has it empty, it returns it as is.
    """
    if df is None or df.empty or "status" not in df.columns or df["status"].isna().all():
        return df
    status = df["status"]
    return df[status.isna() | ((status >= 200) & (status < 300))]

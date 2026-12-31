import os

import numpy as np
import pandas as pd

TRAINING_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "Azure_Traces", "processed-spes", "training_events.csv.gz",
)
TRAINING_DAYS = 12
MINUTES_PER_DAY = 1440
CHUNK_ROWS = 2_000_000

# Reads the Azure training trace (days 1-12) and returns, for each requested
# function_index, a list with the number of calls in every minute of those days,
# oldest first (12 * 1440 = 17,280 numbers). Minutes with no row in the file
# have zero calls. If a function has more than one row for the same minute, the
# counts are added together. The file is read in chunks and only the requested
# functions are kept, so memory use stays small.
def load_training_history(function_indexes, path=TRAINING_FILE):
    wanted = set(function_indexes)
    histories = {
        index: np.zeros(TRAINING_DAYS * MINUTES_PER_DAY, dtype=np.int64)
        for index in wanted
    }
    columns = ["function_index", "day", "minute_of_day", "invocation_count"]
    for chunk in pd.read_csv(path, usecols=columns, chunksize=CHUNK_ROWS):
        chunk = chunk[chunk["function_index"].isin(wanted)]
        for index, rows in chunk.groupby("function_index"):
            positions = (rows["day"] - 1) * MINUTES_PER_DAY + (rows["minute_of_day"] - 1)
            np.add.at(histories[index], positions.to_numpy(), rows["invocation_count"].to_numpy())
    return {index: history.tolist() for index, history in histories.items()}
"""Generate a reviewable list of IS dates from the team's local price cache."""

import json

from data import prep


def sessions():
    output = []
    for year in range(2015, 2022):
        frame = prep.load(f"{year}-01-01", f"{year}-12-31", columns=[])
        dates = frame.date.drop_duplicates().sort_values()
        if (
            dates.empty
            or (dates.dt.day_of_week >= 5).any()
            or dates.dt.month.nunique() != 12
        ):
            raise ValueError(f"{year}년 시세 파일을 확인하세요")
        output.extend(dates.dt.strftime("%Y-%m-%d"))
    return output


if __name__ == "__main__":
    print(json.dumps(sessions(), indent=2))

import argparse
import os

from google.cloud import storage

def main():
    # Creates an argument parsing object
    parser = argparse.ArgumentParser()

    # Registers two argument options
    parser.add_argument("--run-id", required=True,
                        help="schema run id: YYYYMMDD-HHMM-<config><runN>")
    parser.add_argument("--dir", default="results",
                        help="folder containing the schema CSVs")
    # Reads the command line and retruns an object where each argument is an attribute.
    args = parser.parse_args()

    bucket_name = os.environ["GCS_BUCKET"] 
    # Creates a client that talks to Google Cloud Storage
    client = storage.Client()
    bucket = client.bucket(bucket_name)

    # Creates an empty list to report on at the end
    uploaded = []
    # Loops through the folder, skipping anything that is not a csv
    for name in sorted(os.listdir(args.dir)):
        if not name.endswith(".csv"):
            continue
        # Names an object inside the bucket
        blob = bucket.blob(f"{args.run_id}/{name}")
        blob.upload_from_filename(os.path.join(args.dir, name))
        uploaded.append(name)

    # Prints a confirmation that doubles as evidence in the console log
    print(f"Uploaded {len(uploaded)} file(s) to gs://{bucket_name}/{args.run_id}/:")
    for name in uploaded:
        print(f"  {name}")
            
            
if __name__ == "__main__":
    main()
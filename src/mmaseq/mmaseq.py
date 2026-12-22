#!/usr/bin/env python3

from .__version__ import __version__
from .utils.PATH import *
from .utils.logging_setup import initiate_log, adjust_log
from .utils.classes import ResultsAggregator, import_dataset, list_files

import argparse
import multiprocessing
from pathlib import Path
import sys
import re
import pandas as pd
from datetime import datetime
import yaml
import subprocess

def parse_mmaseq():
    # Define command line arguments
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Mixed Microbial Analysis on Sequencing data\n"
            "This is the main module used for executing the MMAseq pipeline.\n"
            "MMAseq is split into the following three executable commands:\n"
            "    * mmacreate - Create input samplesheets for MMAseq\n"
            "    * mmadeploy - Install environment and create databases\n"
            "    * mmaseq - Execute the pipeline.\n"
        )
    )

    parser.add_argument(
        "--samplesheet",
        dest="samplesheet_file",
        required=True,
        help=(
            "Path to samplesheet TSV used by the pipeline. "
            "If the samplesheet doesn't exist, `indir` must be "
            "specified to create one."
        )
    )
    

    parser.add_argument(
        "--deploy_dir",
        dest="deploy_dir",
        default=PKG_DIR / "Deploy",
        help=(
            "Directory used to deploy virtual environment and databases "
            "used during pipeline execution. To reinstall environments "
            "and/or databases, remove the `conda/` and/or the `Databases/` "
            "folders in the deployment directory. (Default: %(default)s)"
        )
    )

    parser.add_argument(
        "--outdir",
        dest="outdir",
        required=True,
        help="Directory used for storing analysis results."
    )

    parser.add_argument(
        "--threads",
        dest="threads",
        default=max(multiprocessing.cpu_count() - 1, 2),
        help=(
            "Amount of threads (cores) to dedicate for executing the pipeline. "
            "Default behavior is all threads minus one (minimal of 2) (Default: %(default)s)"
        )
    )

    parser.add_argument(
        "--resolve",
        dest="resolve",
        action="store_true",
        help=(
            "Resolves absolute paths from samplesheet columns, will "
            "overwrite samplesheet. (Default: %(default)s)"
        )
    )
    
    parser.add_argument(
        "--clean",
        dest="clean",
        action="store_true",
        help=(
            "Remove intermediate folders and files after completion. (Default: %(default)s) "
            "If disabled, intermediate folders are maintained as OUTDIR/SAMPLE/raw/MODULE/ "
            "while result files are copied to OUTDIR/SAMPLE/MODULE/"
        )
    )

    parser.add_argument(
        "--custom",
        dest="custom",
        action="store_true",
        help=(
            "Enable custom species configuration. (Default: %(default)s) "
            "When enabled, species configuration folders (identified as species_configs/ inside the deploy_dir/) will be used. "
            "If the folder doesn't allready exists, MMAseq will throw an error and exit."
        )
    )

    parser.add_argument(
        "--force",
        dest="force",
        action="store_true",
        help=(
            "Force running all rules. (Default: %(default)s) "
            "This will cause all necessary rules for a given run to be executed, "
            "which e.g. run assemblies despite preexisting ones existing. "
            "Mostly useful for forcing deployment, or rerunning a suspicious batch."
        )
    )

    parser.add_argument(
        "--ignore_assemblies",
        dest="ignore_assemblies",
        action="store_true",
        help=(
            "Avoid creating symbolic links of the assemblies into the "
            "pipeline output directory. (Default: %(default)s) "
            "If this is not specified, symbolic links will be created "
            "to the output directory, hence avoiding assembly steps in the "
            "pipeline. Use this option to enforce the pipeline to create "
            "assemblies (Will take extra time) rather than relying on those "
            "specified in the samplesheet."
        )
    )

    parser.add_argument(
        "--longtable",
        dest="longtable",
        action="store_true",
        help=(
            "Generate a long-format results table. (Default: %(default)s) "
        )
    )

    parser.add_argument(
        "--no_widetable",
        dest="no_widetable",
        action="store_true",
        help=(
            "Don't generate a human readable results in an OpenDocument Spreadsheet with aggregated results. (Default: %(default)s) "
        )
    )

    parser.add_argument(
        "--verbosity",
        dest="verbosity",
        type=int,
        choices=[0, 1, 2],
        default=0,
        help=(
            "Adjust the verbosity (Default: %(default)s); "
            "0: Minimal messages, 1: Debug messages and log files if modules fails, "
            "2: Trace messages (appropriate for development)"
        )
    )

    parser.add_argument(
        "--logfile",
        dest="logfile",
        type=str,
        default=None,
        help=(
            "If provided, will redirect log messages from STDOUT to logfile. "
            "(Default: %(default)s) Will be ignored if logfile parent folder "
            "doesn't exist."
        )
    )


     
    parser.add_argument(
        "--latency_wait",
        dest="latency_wait",
        type=int,
        default=0,
        help=(
            "Snakemake option: Wait said seconds if an output file of a job is not present after the job finished."
            " This helps with  if the filesystem suffers from latency"
            "(Default: %(default)s) "
        )
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"MMAseq {__version__}",
    )    


    return parser.parse_args()


def resolve_path(path, samplesheet_file):
    logger.trace(
        f"resolve_path(\n - path: {path}\n - "
        f"samplesheet_file: {samplesheet_file})"
    )

    # Determine possible file paths
    path_absolute = path.is_absolute()
    path_from_cwd = CWD / path
    path_from_samplesheet_dir = samplesheet_file.resolve().parent / path

    # Hierarchically look through potential file paths
    if path_absolute and path.exists():
        absolute = path
        logger.trace(
            f"Path is absolute, no resolving needed:\n - {absolute}"
        )
    elif not path_absolute and path_from_cwd.exists():
        absolute = path_from_cwd.resolve()
        logger.trace(
            f"Path is not absolute, but found relative to current location:"
            f"\n - {absolute}"
        )
    elif not path_absolute and path_from_samplesheet_dir.exists():
        absolute = path_from_samplesheet_dir.resolve()
        logger.trace((
            f"Path is not absolute, but found relative to samplesheet:"
            f"\n - {absolute}"
        ))

    else:
        # Abort if file path was unsolvable
        logger.warning(
            f"Unable to resolve sample path: {path}. Skipping!"
        )
        absolute = path
        
    return absolute


def resolve_samplesheet_paths(samplesheet_file, outdir):
    """
    Converts all read1/read2/assembly paths in the samplesheet
    into absolute paths using resolve_path().
    This guarantees that Snakemake always receives valid paths.
    """
    logger.trace(
        f"resolve_samplesheet_paths(\n - samplesheet_file: {samplesheet_file}"
        f"\n - outdir: {outdir})"
    )

    def fix(path):
        # Ensure that path is specified
        if isinstance(path, str) and path.lower() not in ["na", ""]:

            # Resolve path to absolute
            path = resolve_path(Path(path), samplesheet_file)

        return path


    samplesheet = pd.read_csv(samplesheet_file, sep="\t").copy()  # why copy?


    # Resolve read and assembly file paths
    samplesheet["read1"] = samplesheet["read1"].apply(fix)
    samplesheet["read2"] = samplesheet["read2"].apply(fix)
    samplesheet["assembly"] = samplesheet["assembly"].apply(fix)

    # Write samplesheet with resolved paths
    samplesheet_resolved_file = outdir / re.sub(
        ".tsv", "_resolved.tsv", str(samplesheet_file.name)
    )

    logger.debug(f"Writing samplesheet with resolved paths {samplesheet_resolved_file}")

    if not outdir.exists():
        outdir.mkdir(parents=True)
    samplesheet.to_csv(
        samplesheet_resolved_file,
        sep="\t",
        index=False
    )

    return samplesheet_resolved_file


def create_config(samplesheet_file,
                  outdir,
                  ignore_assemblies,
                  force,
                  deploy_dir,
                  species_configs,
                  logdir,
                  verbosity
                  ):

    logger.trace(("create_config(\n"
                  f"samplesheet_file = {samplesheet_file}\n"
                  f"outdir = {outdir}\n"
                  f"ignore_assemblies = {ignore_assemblies}\n"
                  f"force = {force}\n"
                  f"deploy_dir = {deploy_dir}\n"
                  f"species_configs = {species_configs}\n"
                  f"logdir = {logdir}\n"
                  f"verbosity: {verbosity}"
                  ")"))

    # Determine config file
    outdir = outdir.resolve()
    config_file = outdir / "config.yaml"

    # Check whether config file exists
    if not config_file.exists():
        logger.trace(f"Creating new config file {config_file}")
        if not outdir.exists():
            logger.trace(
                f"Output directory does not exist, creating directory {outdir}"
            )

            outdir.mkdir(parents = True)

    if force:
        ignore_assemblies = True

    # Record config contents
    config = {
        "samplesheet": str(samplesheet_file),
        "deploy_dir": str(deploy_dir),
        "species_configs": str(species_configs),
        "ignore_assemblies": ignore_assemblies,
        "outdir": str(outdir),
        "logdir": str(logdir),
        "verbosity": int(verbosity)
    }

    logger.debug(f"Writing config file to {config_file}")
    with open(config_file, "w") as config_yaml:
        yaml.safe_dump(config, config_yaml)

    # Return the path of newly create config file
    return config_file


def link_assemblies(
    samples,
    outdir,
    ignore_assemblies
):
    logger.trace(
        f"link_assemblies(\n\t"
        f"samples = NOT SHOWN!\n\t"
        f"outdir = {outdir}\n\t"
        f"ignore_assemblies: {ignore_assemblies}\n)"
    )

    logger.debug("Initiating assembly symlinking")
    # Iterating over sample configurations
    for sample in samples.values():

        assembly_path = sample.assembly()

        # Attempt to locate relative paths from assembly listed in sheet
        if assembly_path is None:
            logger.trace(f"Skipping assembly for {sample.name}")
            continue
        elif not assembly_path.exists():
            logger.warning(
                f"Failed to locate assembly file for {sample.name} at {assembly_path}"
                "\nSkipping!"
            )
            continue

        # Handle if assembly file exists with a valid path
        logger.trace(f"Assembly found at {assembly_path}")

        # Determine assemblers specified in sample configs
        module_assemblers = set()

        for module in sample.modules.values():
            module_assemblers.update(module.assembler)

        # Define assembly type from sample configurations
        for assembler in module_assemblers:
            assembly_dir = outdir / sample.name / "raw" / assembler
            destination = assembly_dir / f"{assembler}_{sample.name}.fasta"

            # Ensure output assembly results directory exists
            if not assembly_dir.exists():
                assembly_dir.mkdir(parents = True)

            # Handle destination when being broken links
            if destination.is_symlink() and not destination.exists(follow_symlinks = True):
                logger.warning((
                    f"Assembly results directory is a "
                    f"broken link -> unlinking: {destination}"
                ))
                destination.unlink()

            # Ignore pre-existing functional symbolic links at destination
            elif destination.is_symlink():
                logger.debug((
                    f"Assembly already linked to results directory. "
                    f"Skipping {destination.name}"
                ))
                continue

            # Note if assembly file allready exists, but not as a link
            if destination.exists():
                logger.debug(
                    f"File exists and is not a symlink {destination}. Skipping!"
                )

                continue

            # Initiate symlink creation
            logger.debug((
                f"Creating symlink: {assembly_path} -> {destination}"
            ))
            
            # Relative link targets resolve from the link's directory, not CWD
            destination.symlink_to(assembly_path.resolve())
    
    return None


def create_command(threads, 
                   config_file, 
                   conda_dir,
                   force,
                   clean,
                   latency_wait,
                   arguments = None):
    logger.trace(("create_command(\n"
                  f"config_file={config_file}\n"
                  f"conda_dir={conda_dir}\n"
                  f"force={force}\n"
                  f"clean={clean}\n"
                  f"latency_wait={latency_wait}\n"
                  f"arguments={arguments})"))

    # Define arguments and rules as a single string
    additionals = " ".join(arguments) if arguments else ""

    if force:
        additionals += "--forceall "
    
    if clean:
        additionals += "clean "

    # Determine command
    command = (
        "snakemake --use-conda "
        f"--cores {threads} "
        "--keep-going "
        "--rerun-incomplete "
        f"--configfile {config_file} "
        f"--snakefile {SNAKEFILE} "
        f"--conda-prefix {conda_dir} "
        f"--latency-wait {latency_wait} "
        f"{additionals} "
    )

    return command


def execute_snakemake(command):
    logger.debug(f"Executing:\n{command}")
    status = subprocess.Popen(command, shell = True).wait()
    return status


def mmaseq(args):

    # Define user input
    samplesheet_file = Path(args.samplesheet_file)
    deploy_dir = Path(args.deploy_dir)
    outdir = Path(args.outdir)
    threads = args.threads
    resolve = args.resolve
    clean = args.clean
    custom = args.custom
    force = args.force
    longtable = args.longtable
    no_widetable = args.no_widetable
    ignore_assemblies = args.ignore_assemblies
    latency_wait = args.latency_wait
    verbosity = args.verbosity

    # Resolve other objects
    logdir = outdir / "Logs"
    conda_dir = (deploy_dir / "conda").resolve()
    logger.trace((f"User arguments and deduced variables:\n - "
                  f"samplesheet_file: {samplesheet_file}\n - "
                  f"deploy_dir: {deploy_dir}\n - "
                  f"outdir: {outdir}\n - "
                  f"threads: {threads}\n - "
                  f"resolve: {resolve}\n - "
                  f"latency_wait: {latency_wait}\n - "
                  f"ignore_assemblies: {ignore_assemblies}\n - "
                  f"conda_dir: {conda_dir}"))

    # Handle missing samplesheet
    if not samplesheet_file.exists():
        logger.error(f"Samplesheet not found.\n "
                     f"Execute the create module first\n"
                     f"Aborting!")
        sys.exit(1)

    # Enable path normalization
    if resolve:
        samplesheet_file = resolve_samplesheet_paths(samplesheet_file, outdir)
        logger.info("Resolved the file paths stated in the samplesheet")

    species_configs = SPE_CONFIGS
    if custom:
        species_configs = deploy_dir / "species_configs"

        if not species_configs.exists():
            logger.error((
                f"Species configuration folder not detected in {deploy_dir}. "
                f"To generate your own species configurations folder, run: \n"
                f"mmadeploy --deploy_dir {deploy_dir} --threads {threads}"
            ))
            sys.exit(1)
    else:
        logger.info("Species configurations folder successfully detected.")

    logger.debug("Creating pipeline configuration file")
    config_file = create_config(samplesheet_file = samplesheet_file, 
                           outdir = outdir,
                           ignore_assemblies = ignore_assemblies,
                           force = force,
                           deploy_dir = deploy_dir,
                           species_configs = species_configs,
                           logdir = logdir,     
                           verbosity = verbosity
                           )

    samples = import_dataset(
        samplesheet_file = samplesheet_file,
        config_dir = species_configs,
        outpath = outdir,
        ignore_assemblies = ignore_assemblies,
        logdir = logdir
    )

    if ignore_assemblies or force:
        logger.info("Assemblies in samplesheet will not replace "
                    "assembly steps in the pipeline. This might take some time!")
    else:
        logger.info("Assemblies in samplesheet will be used to skip "
                    "assembly steps in the pipeline, where applicable!")
        link_assemblies(samples, outdir, ignore_assemblies)


    logger.debug("Creating pipeline command")
    command = create_command(threads,
                             config_file, 
                             conda_dir,
                             force,
                             clean,
                             latency_wait
                             )

    logger.info(
        "Executing pipeline for Mixed Microbial Analysis on Sequencing data"
    )
    run_status = execute_snakemake(command)

    results_aggregator = ResultsAggregator(samples)

    # Created before checking the Snakemake exit status, so the results of the
    # modules that succeeded are still collected when others failed
    if longtable:
        long_file = outdir / "MMAseq_long.tsv"
        long = results_aggregator.generate_long_results()

        logger.info(f"Creating long table output to: {long_file}")
        long.to_csv(long_file, sep = "\t", index = False)

    if not no_widetable:
        wide_file = outdir / "MMAseq_wide.ods"
        results_aggregator.create_wide_results(wide_file)

    if run_status != 0:
        logger.error("Something went wrong while executing snakemake.")

        print("\n#####################################")
        logger.info("Creating module status report.")
        logger.debug(f"Including logs.")

        for smpl in samples:
            sample = samples.get(smpl)
            sample.show_failed(verbosity)

        print("#####################################")

        if verbosity == 0:
            logger.info("For more details rerun with `--verbosity 1`")

        sys.exit(1)



def launcher() -> None:
    # Parse user input
    args = parse_mmaseq()

    # Initiate logging
    adjust_log(logger, args.verbosity, args.logfile)

    mmaseq(args)

    logger.info("MMAseq successful!")

# Initiate logging
logger = initiate_log("MMAseq")

from dataclasses import dataclass, field
from pathlib import Path
from yaml import safe_load
import pandas as pd
from itertools import product
from .logging_setup import initiate_log


@dataclass
class Input:
    read1: Path | None = None
    read2: Path | None = None
    assembly: Path | None = None
    config: str = "default.yaml"

    def __post_init__(self):
        for attr in ("read1", "read2", "assembly"):
            value = getattr(self, attr)

            if not pd.isnull(value):
                if Path(value).exists():
                    setattr(self, attr, Path(value))
                    continue


            setattr(self, attr, None)


    @property
    def read_type(self) -> str | None:
        # Define paired read_type
        if self.read1 is not None and self.read2 is not None:
            return "paired"

        # Define long read type
        if self.read1 is not None:
            return "long"
        
        # Define missing reads
        return None


@dataclass
class Module:
    name: str
    options: str = ""
    database: list[str] = field(default_factory=list)
    assembler: list[str] = field(default_factory=list)
    ignore: bool = False
    reads: bool = False
    config: dict = field(default_factory=dict)
    raw: list[Path] = field(default_factory=list)
    results: list[Path] = field(default_factory=list)
    logfile: Path | None = None


    @property
    def success(self):

        if self.raw and all(path.exists() for path in self.raw) or self.ignore:
            return True

        return False

    def show_log(self, verbosity):
        if verbosity > 0 and self.logfile.exists():
            print(self.logfile.read_text())
        


@dataclass
class Sample:
    name: str
    config_file: Path
    inputs:  Input
    outdir: Path
    modules: dict[str, Module] = field(default_factory = dict)

    def read1(self):
        return self.inputs.read1
    

    def read2(self):
        return self.inputs.read2

    
    def assembly(self):
        return self.inputs.assembly

    def assembler(self, module):
        for mod, module_object in self.modules.items():
            if module == module_object.name:
                module_object.assembler


    def options(self, module):
        for mod, module_object in self.modules.items():
            if module == module_object.name:
                return module_object.options

        return ''


    def configs(self, module, section):
        for mod, module_object in self.modules.items():
            if module == module_object.name:
                return module_object.config.get(section)

        return ''


    def raw(self, module):
        for mod, module_object in self.modules.items():
            if module == module_object.name:
                return module_object.raw

        return ''


    def results(self, module):
        for mod, module_object in self.modules.items():
            if module == module_object.name:
                return module_object.results

        return ''

    @property
    def rawdir(self):
        return self.outdir / "raw"


    def all_raw(self):
        all_modules = self.modules.keys()

        all_raw = []

        for module in all_modules:
            module = self.modules.get(module)

            if module.raw:
                for raw in module.raw:
                    all_raw.append(raw)

        return all_raw


    def all_results(self):
        all_modules = self.modules.keys()

        all_results = []

        for module in all_modules:
            module = self.modules.get(module)

            if module.results:
                for res in module.results:
                    all_results.append(res)

        return all_results


    def show_failed(self, verbosity):
        for mod in self.modules:
            module = self.modules.get(mod)

            if not module.success and module.logfile.exists():
                print(f"{self.name}-{mod}: Failed!")
                if verbosity > 0:
                    show_failed_logs(module)
            elif not module.success:
                print(f"{self.name}-{mod}: Not executed!")


    def populate_modules(self, ignore_assemblies, logdir):
        modules = {}

        static_fields = [
            "options",
            "database",
            "assembler",
            "ignore",
            "reads"
        ]

        with open(self.config_file) as cfg_read:
            configs_raw = safe_load(cfg_read)

        for module, components in configs_raw.items():
            opt = components.get("options", "")
            db = as_list(components.get("database"))
            # Only modules run on an assembly use the samplesheet assembly,
            # and only if it exists, as missing assemblies are not linked
            if (
                self.assembly()
                and self.assembly().exists()
                and not ignore_assemblies
                and components.get("assembler")
            ):
                asm = ["UnkwnAsmblr"]
            else:
                asm = as_list(components.get("assembler"))
            ignr = components.get("ignore", False)
            rds = components.get("reads", False)

            config = {
                key: value
                for key,value in components.items()
                if key not in static_fields
            }

            # Determine output file exts
            exts = determine_outfile_exts(reads = rds, database = db, assembly = asm)

            # Determine sample read type
            read_type = self.inputs.read_type

            read_str = ""
            if rds and read_type:
                read_str = f"{read_type}/"

            module_dir = f"{read_str}/{module}".lstrip("/")

            raw = None
            results = None
            if not ignr:
                raw = [self.rawdir / module_dir / f"{module}{ext}".lstrip("/") for ext in exts]
                results = [self.outdir / f"{module}{ext}".lstrip("/") for ext in exts]
            
            db_values = db or [None]
            asm_values = asm or [None]

            for db_value, asm_value in product(db_values, asm_values):

                suffix = "_".join(
                    str(value)
                    for value in (db_value, asm_value)
                    if value is not None
                )

                module_name = f"{module}_{suffix}" if suffix else module

                log_file = logdir / f"{module_name}_{self.name}.log"
                if rds:
                    log_file = logdir / "reads" / f"{module_name}_{self.name}.log"

                mod = Module(
                    name = module,
                    options = opt,
                    database = db,
                    assembler = asm,
                    ignore = ignr,
                    reads = rds,
                    config = config,
                    raw = raw,
                    results = results,
                    logfile = log_file
                )

                modules.update({module_name : mod})

                self.modules = modules

        return self




class ResultsAggregator:
    """
    A class to aggregate results from multiple samples and modules into a long-format DataFrame.
    """

    def __init__(self, samples: dict[str, Sample]):
        """
        Initializes the ResultsAggregator with a dictionary of Sample objects.

        Args:
            samples (dict): A dictionary where keys are sample names and values are Sample objects.
        """
        self.samples = samples

    def module_statuses(self, outdir: Path, verbosity) -> None:
        """Write module completion status for each configured sample."""
        statuses = []
        module_statuses = []

        failures = []

        for sample_name, sample in self.samples.items():
            for module_name, module in sample.modules.items():

                if module.ignore:
                    continue

                if not module.success:
                    failures.append({
                        "sample": sample_name,
                        "module": module_name,
                        "status": "FAILED"
                    })

                    module.show_log(verbosity)

        if failures:
            print("\nFailed modules:")

            for failure in failures:
                print(
                    f"{failure['sample']:<25}"
                    f"{failure['module']:<25}"
                    f"{failure['status']}"
                )

        module_status_file = outdir / "module_status.tsv"
        pd.DataFrame(module_statuses).to_csv(
            module_status_file,
            sep="\t",
            index=False,
        )


    def generate_long_results(self) -> pd.DataFrame:
        """
        Generates a concatenated long-format DataFrame from all result files.

        Returns:
            Concatenated long-format DataFrame from all result files. If no
            usable result files are available, returns an empty DataFrame with
            the expected columns.
        """
        long_results = []
        missing_files = []

        for sample_name, sample in self.samples.items():
            for module_name, module in sample.modules.items():
                if module.ignore or not module.results:
                    continue

                for file in module.results:
                    # Results from failed jobs are missing, as Snakemake is run
                    # with --keep-going and the table is made despite failures
                    if not file.exists():
                        missing_files.append(f"{sample_name}: {file.name}")
                        continue

                    try:
                        sample_results = pd.read_csv(file, sep="\t", index_col=False)
                    except pd.errors.EmptyDataError:
                        logger.warning(
                            f"Results file {file.name} for {sample_name} is empty. "
                            "Skipping!"
                        )
                        continue

                    # Determine whether the long table format is already observed
                    sample_long = sample_results
                    required_columns = {
                        "Sample", "Module", "File", "Row", "Column", "Value"
                    }
                    if required_columns.issubset(sample_results.columns):
                        # The sample sheet is authoritative. Some tools include
                        # assembler-specific prefixes in their Sample field.
                        sample_long = sample_results.copy()
                        sample_long["Sample"] = sample_name
                    else:
                        sample_long = self.unpivot_results(
                            sample_name, module, file, sample_results
                        )

                    long_results.append(sample_long)

        if missing_files:
            logger.warning(
                f"Skipping {len(missing_files)} missing results file(s):\n - "
                + "\n - ".join(missing_files)
            )

        if not long_results:
            return pd.DataFrame(
                columns=["Sample", "Module", "File", "Row", "Column", "Value"]
            )

        return pd.concat(long_results, ignore_index=True)

    
    def unpivot_results(self, sample, module, file, results) -> pd.DataFrame:
        """
        Unpivots a results DataFrame into a long-format DataFrame.

        Args:
            sample (str): Sample name.
            module (str): Module name.
            file (Path): Path object of the results file.
            results (pd.DataFrame): DataFrame containing the results.

        Returns:
            pd.DataFrame: Long-format DataFrame with columns Sample, Module, File, Row, Column, Value.
        """
        # Convert index to row number column starting from row 1 without
        # mutating the caller's DataFrame.
        results = results.copy()
        results.index += 1
        results = results.reset_index(names="Row")

        # Generate long list format of results file
        results_long = results.melt(
            id_vars="Row",
            var_name="Column",
            value_name="Value"
        )

        # add columns in a single assignment (faster than multiple insert calls)
        results_long[["Sample", "Module", "File"]] = [sample, module.name, file.name]

        # if you want a specific column order:
        cols = ["Sample", "Module", "File", "Row", "Column", "Value"]
        results_long = results_long[cols]

        return results_long

    
    def create_wide_results(self, output_file: str) -> Path | None:
        output_file = str(output_file)
    
        module_frames: dict[str, list[pd.DataFrame]] = {}
    
        for sample_name, sample in self.samples.items():
            # The flat file list identifies which files to process. The mapping
            # retains the module name associated with each path.
            path_to_module = {
                Path(path): module.name
                for module in sample.modules.values()
                for path in module.raw or []
            }
    
            files = sample.all_results()
    
            for file in files:
                file = Path(file)
    
                # Only include TSV files.
                if file.suffix.lower() != ".tsv":
                    continue
    
                if not file.is_file():
                    logger.warning("Skipping missing results file: %s", file)
                    continue
    
                module_name = path_to_module.get(file)
                if module_name is None:
                    logger.warning(
                        "Could not match results file to a module; skipping: %s",
                        file,
                    )
                    continue
    
                try:
                    results = pd.read_csv(file, sep="\t", dtype=str)
                except pd.errors.EmptyDataError:
                    logger.warning("Skipping empty results file: %s", file)
                    continue
    
                # Match the R behavior: move existing sample-related columns
                # to the front; otherwise add a sample column.
                sample_columns = [
                    column
                    for column in results.columns
                    if "sample" in column.lower()
                ]
                other_columns = [
                    column
                    for column in results.columns
                    if column not in sample_columns
                ]
    
                if sample_columns:
                    results = results[sample_columns + other_columns]
                else:
                    results.insert(0, "sample", sample_name)
    
                module_frames.setdefault(module_name, []).append(results)
    
        if not module_frames:
            logger.warning("No readable TSV result files found; no workbook written.")
            return None
    
        # Keep module insertion order, with rows appended in sample/file order.
        with pd.ExcelWriter(output_file, engine="odf") as writer:
            for module_name, dataframes in module_frames.items():
                # Combine results from all samples belonging to this module
                dataframe = pd.concat(dataframes, ignore_index=True)
        
                dataframe.to_excel(
                    writer,
                    sheet_name=module_name,
                    index=False
                    )
    
        return output_file


def show_failed_logs(module):
            if module.logfile.exists():
                print(f"\n{(Path(module.logfile).read_text())}\n")
            else:
                print(f"No log file created!")


def as_list(value):
    if not value:
        return []

    if isinstance(value, list):
        return value

    return [value]


def determine_outfile_exts(reads, database, assembly):

    if reads:
        assembly = None

    db_strings = [f"_{db}" for db in database] if database else []
    asm_strings = [f"_{asm}" for asm in assembly] if assembly else []

    # Neither database nor assembler specified
    if not db_strings and not asm_strings:
        return [".tsv"]

    # Combine every database with every assembler
    if db_strings and asm_strings:
        return [
            f"{db}{asm}.tsv"
            for db, asm in product(db_strings, asm_strings)
        ]

    # Only databases
    if db_strings:
        return [f"{db}.tsv" for db in db_strings]

    # Only assemblers
    return [f"{asm}.tsv" for asm in asm_strings]


def import_dataset(samplesheet_file, config_dir, outpath, ignore_assemblies, logdir):

    samplesheet = pd.read_csv(
        samplesheet_file,
        sep='\t'
    ).set_index("sample_name")

    samples = {}
    for sample in samplesheet.index:
        read1 = samplesheet.at[sample, "read1"]
        read2 = samplesheet.at[sample, "read2"]
        assembly = samplesheet.at[sample, "assembly"]

        config = Path(samplesheet.at[sample, "config"])

        config_file = config_dir / config

        if not config_file.exists():
            logger.warning(f"Configuration file {config} not found, reverting to 'default.yaml'.\n - Check the configuration folder: {config_dir}\n - OR check your samplesheet: {samplesheet_file}.")
            config = "default.yaml"
            config_file = config_dir / config
            if not config_file.exists():
                logger.error("The default configuration file could not be found")
                raise FileNotFoundError(f"{config_file} not found. If you see this error but DID NOT use the `--custom` flag, the installation is corrupt! -> Reinstall MMAseq!")
            

        smpl = Sample(
            name = sample,
            config_file = config_file,
            inputs = Input(read1, read2, assembly),
            outdir = outpath / sample
        ).populate_modules(
            ignore_assemblies = ignore_assemblies,
            logdir = logdir
        )

        samples.update({sample: smpl})


    return samples


def list_files(samples, raw = False):
    files = []
    for sample_id in samples.keys():
        sample = samples.get(sample_id)

        if raw:
            for raw_file in sample.all_raw():
                files.append(raw_file)
        else:
            for res_file in sample.all_results():
                files.append(res_file)

    return files

# Shares the launcher's logger, as only that has handlers attached
logger = initiate_log("Sample Classes")

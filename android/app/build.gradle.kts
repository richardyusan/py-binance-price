import java.util.Properties

plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

// The version is the one of the Python app: APP_VERSION in termux/core.py
val repo: File = rootDir.parentFile
val appVersion = Regex("""APP_VERSION = "(\d+)\.(\d+)\.(\d+)"""")
    .find(repo.resolve("termux/core.py").readText())!!.groupValues.drop(1).map { it.toInt() }

// Nearly every phone since 2017 is arm64-v8a. For an emulator: -Pabis=x86_64
val abis = (findProperty("abis") as String? ?: "arm64-v8a").split(",")

// Signing key: android/keystore.properties, see README.md. Without it the release is not signed.
val keystore = Properties().apply {
    rootDir.resolve("keystore.properties").takeIf { it.exists() }?.reader()?.use { load(it) }
}

android {
    namespace = "io.github.richardyusan.binanceprice"
    compileSdk = 36

    defaultConfig {
        applicationId = "io.github.richardyusan.binanceprice"
        minSdk = 24
        targetSdk = 36
        versionName = appVersion.joinToString(".")
        versionCode = appVersion.let { (major, minor, patch) -> major * 10000 + minor * 100 + patch }
        ndk { abiFilters += abis }
    }
    signingConfigs {
        if (!keystore.isEmpty) create("release") {
            storeFile = rootDir.resolve(keystore.getProperty("storeFile"))
            storePassword = keystore.getProperty("storePassword")
            keyAlias = keystore.getProperty("keyAlias")
            keyPassword = keystore.getProperty("keyPassword")
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release")
        }
    }
    packaging {
        jniLibs.useLegacyPackaging = true  // compressed: a much smaller download
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }
}

// The app itself is the Python code of the Termux version, used unchanged.
val pythonApp by tasks.registering(Sync::class) {
    from(repo.resolve("termux")) { include("*.py") }
    from(repo) { include("net.py", "icon.png") }
    from("src/main/python") { include("*.py") }
    into(layout.buildDirectory.dir("python-app"))
}

chaquopy {
    defaultConfig {
        version = "3.13"
        pip {
            install("pillow==11.0.0")
            install("termuxgui==0.1.6")
        }
    }
    sourceSets {
        getByName("main") { setSrcDirs(listOf(layout.buildDirectory.dir("python-app"))) }
    }
}
tasks.matching { it.name.matches(Regex("merge.*PythonSources")) }.configureEach { dependsOn(pythonApp) }

dependencies {
    implementation("androidx.core:core:1.13.1")
    implementation("androidx.swiperefreshlayout:swiperefreshlayout:1.1.0")
}

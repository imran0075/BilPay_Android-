plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.security:security-crypto:1.1.0-alpha06")
}

android {
    namespace = "com.bilpay.app"
    compileSdk = 35

    signingConfigs {
        create("release") {
            val keystorePath = System.getenv("BILPAY_KEYSTORE_PATH")
            if (!keystorePath.isNullOrBlank()) {
                storeFile = file(keystorePath)
                storeType = System.getenv("BILPAY_KEYSTORE_TYPE")
                storePassword = System.getenv("BILPAY_STORE_PASSWORD")
                keyAlias = System.getenv("BILPAY_KEY_ALIAS")
                keyPassword = System.getenv("BILPAY_KEY_PASSWORD")
            }
        }
    }

    buildFeatures { buildConfig = true }

    defaultConfig {
        applicationId = "com.bpay.test"
        minSdk = 23
        targetSdk = 35
        versionCode = 18
        versionName = "1.3.4"
        val configuredApiUrl = (project.findProperty("BILPAY_API_BASE_URL") as String?)?.trim()
        val apiBaseUrl = configuredApiUrl?.takeIf { it.isNotEmpty() } ?: "https://bilpay-api-5b57.onrender.com"
        buildConfigField("String", "API_BASE_URL", "\"$apiBaseUrl\"")
    }

    buildTypes {
        getByName("debug") {
            // Keep the test app's debug build separate from its installable release build.
            applicationIdSuffix = ".debug"
            buildConfigField("String", "API_BASE_URL", "\"https://bilpay-sandbox-api-v2.onrender.com\"")
        }
        getByName("release") {
            // Use the stable CI debug identity only as a temporary installable fallback.
            // A genuine production release still requires the private permanent keystore.
            val permanentKeyConfigured = !System.getenv("BILPAY_KEYSTORE_PATH").isNullOrBlank()
            signingConfig = if (permanentKeyConfigured) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions { jvmTarget = "17" }
}
